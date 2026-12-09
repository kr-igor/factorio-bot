-- Checkpoint saves (ap_save {name}): the companion saves the game under a name of its own.
--
--   checkpoint.save(name) -> {saved = name, tick, paused}  or bridge.fail(...)
--
-- Refused (nothing saved):
--   * a name that does not start with PREFIX ("autopilot-") or holds anything but letters,
--     digits, "-" and "_" (no path, no extension; at most MAX_NAME characters) -> bad_args. So a
--     save can only ever overwrite another "autopilot-..." save, never one of the player's own;
--   * a single-player game (game.is_multiplayer() false: game.server_save only saves on a
--     server, a hosted or dedicated one) -> not_multiplayer;
--   * the game failing to write it (save_failed, with the game's message).
-- game.server_save(name) writes <write-data>/saves/<name>.zip on the server (on the dedicated
-- test server: the harness's own server directory; on a game the player hosts: the player's
-- saves directory). It changes nothing in the world and does not unpause the game (measured on
-- the test server: the tick does not move). Audit item 18 in honesty.lua.

local bridge = require("scripts.bridge")

local checkpoint = {}

checkpoint.PREFIX = "autopilot-"
local MAX_NAME = 100

function checkpoint.check_name(name)
  if type(name) ~= "string" or name == "" then
    return "name must be a save name starting with " .. checkpoint.PREFIX
  end
  if name:sub(1, #checkpoint.PREFIX) ~= checkpoint.PREFIX then
    return "the save name must start with " .. checkpoint.PREFIX .. " (got " .. name .. "): " ..
           "only the autopilot's own saves are written"
  end
  if #name > MAX_NAME or #name == #checkpoint.PREFIX or not name:match("^[%w%-_]+$") then
    return "the save name may hold only letters, digits, - and _ after " .. checkpoint.PREFIX ..
           " (at most " .. MAX_NAME .. " characters, no path or extension)"
  end
  return nil
end

function checkpoint.save(name)
  local why = checkpoint.check_name(name)
  if why then bridge.fail("bad_args", why) end
  local ok, mp = pcall(function() return game.is_multiplayer() end)
  if not (ok and mp) then
    bridge.fail("not_multiplayer", "game.server_save saves only a multiplayer game (host the "
                .. "game, or run a dedicated server)")
  end
  local saved, err = pcall(function() game.server_save(name) end)  -- audit: 18
  if not saved then
    -- e.g. the server's write-data has no saves directory (measured on the test server:
    -- "filesystem error: in canonical: No such file or directory [.../saves]")
    bridge.fail("save_failed", tostring(err):match("^[^\n]*"))
  end
  return {saved = name, tick = game.tick, paused = game.tick_paused}
end

-- ap_speed {speed}: the controller's game speed for a long run (the player allowed 4x on their
-- client, 2026-12-09). Never one of Claude's tools (the companion exposes no tool for it); RCON
-- only, like every ap_ command. 0.25 <= speed <= 4. Every action still takes its game ticks, so
-- only wall time changes; ap_setup reports game_speed in the run's setup. Audit item 19.
checkpoint.MIN_SPEED, checkpoint.MAX_SPEED = 0.25, 4

function checkpoint.set_speed(speed)
  local s = tonumber(speed)
  if s == nil or s ~= s or s < checkpoint.MIN_SPEED or s > checkpoint.MAX_SPEED then
    bridge.fail("bad_args", "speed must be a number from " .. checkpoint.MIN_SPEED .. " to " ..
                checkpoint.MAX_SPEED)
  end
  local before = game.speed
  game.speed = s  -- audit: 19
  return {before = before, speed = game.speed, tick = game.tick}
end

return checkpoint
