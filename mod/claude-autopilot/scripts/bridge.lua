-- RCON-only commands with JSON in and one line of JSON out.
--
-- bridge.register(name, handler): handler(args) -> table or nil. The wrapper
--   * refuses chat use (event.player_index ~= nil): prints {"ok":false,"error":"rcon_only"} to that
--     player and does nothing else;
--   * decodes the parameter as a JSON object ({} when empty), else replies bad_args;
--   * replies rcon.print(table_to_json(result)) with ok=true set;
--   * turns bridge.fail(code, detail) into {"ok":false,"error":code,"detail":detail};
--   * turns any other Lua error into error "lua_error" (and log()s it with a traceback), so a bug
--     answers the companion instead of breaking the game.
--   * times the command (decode, handler, JSON) with the game's profiler and appends it to the
--     reply as "_lua":"Duration: <ms>ms" (its last field; the companion's RCON client strips it:
--     autopilot/perf.py). A handler may return LuaProfilers in a `__profilers` table ({key =
--     profiler}): they are added the same way, "<key>":"Duration: ...". Such a reply is printed
--     as a localised string (a profiler prints only as one); without a profiler (the Lua tests'
--     fake helpers) it is the plain JSON line.

local perf = require("scripts.perf")

local bridge = {}

local Failure = {}
Failure.__index = Failure

local registered = {}

function bridge.fail(code, detail)
  error(setmetatable({code = code, detail = detail}, Failure), 0)
end

-- args[key] must be a non-empty string; returns it.
function bridge.string_arg(args, key)
  local v = args[key]
  if type(v) ~= "string" or v == "" then
    bridge.fail("bad_args", key .. " must be a non-empty string")
  end
  return v
end

local function to_json(t)
  return helpers.table_to_json(t)
end

local function error_reply(code, detail)
  return {ok = false, error = code, detail = detail}
end

-- nil or a JSON object (as a table); second value explains a failure.
local function decode(parameter)
  if parameter == nil or parameter:match("^%s*$") then return {} end
  local ok, t = pcall(helpers.json_to_table, parameter)
  if not ok or type(t) ~= "table" then
    return nil, "args must be a JSON object: " .. parameter:sub(1, 200)
  end
  return t
end

local function traceback(err)
  if getmetatable(err) == Failure then return err end
  if debug and debug.traceback then return debug.traceback(tostring(err), 2) end
  return tostring(err)
end

-- function(args, reply): called with every successful reply before it is sent (control.lua: the
-- game events for a command asked with game_events = true).
local after = nil
function bridge.set_after(fn) after = fn end

local function run_handler(name, handler, parameter)
  local args, why = decode(parameter)
  if args == nil then return error_reply("bad_args", why) end
  local ok, res = xpcall(handler, traceback, args)
  if ok then
    res = res or {}
    if after then
      local ok2, err = pcall(after, args, res)
      if not ok2 then log("[claude-autopilot] /" .. name .. " reply hook failed: " .. tostring(err)) end
    end
    res.ok = true
    return res
  end
  if getmetatable(res) == Failure then return error_reply(res.code, res.detail) end
  log("[claude-autopilot] /" .. name .. " failed: " .. tostring(res))
  local first_line = tostring(res):match("^[^\n]*")
  return error_reply("lua_error", first_line)
end

function bridge.register(name, handler)
  assert(not registered[name], "command registered twice: " .. name)
  registered[name] = true
  commands.add_command(name, "claude-autopilot (RCON only)", function(event)
    if event.player_index ~= nil then
      local player = game.get_player(event.player_index)
      if player then
        player.print(to_json({ok = false, error = "rcon_only"}), {skip = defines.print_skip.never})
      end
      return
    end
    local timer = perf.timer()
    local reply = run_handler(name, handler, event.parameter)
    local profilers = reply.__profilers
    reply.__profilers = nil
    local text = to_json(reply)
    if timer == nil then
      rcon.print(text)
      return
    end
    timer.stop()
    -- {"", head, ...}: a localised string concatenating its parameters; grouped so no level
    -- holds more than the game's 20 parameters.
    local parts = {"", text:sub(1, -2)}
    for key, p in pairs(profilers or {}) do
      parts[#parts + 1] = {"", ',"' .. key .. '":"', p, '"'}
    end
    parts[#parts + 1] = {"", ',"_lua":"', timer, '"}'}
    while #parts > 20 do
      local grouped = {""}
      for i = 2, #parts, 19 do
        local g = {""}
        for j = i, math.min(i + 18, #parts) do g[#g + 1] = parts[j] end
        grouped[#grouped + 1] = g
      end
      parts = grouped
    end
    rcon.print(parts)
  end)
end

return bridge
