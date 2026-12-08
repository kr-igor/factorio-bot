-- Dev-only commands for the in-game test harness (ingame/harness.py). Never shipped with
-- claude-autopilot and never active in a player's run.
--
-- Every command is RCON-only: typed in chat (player_index ~= nil) it prints
-- {"ok":false,"error":"rcon_only"} to that player and does nothing. Replies are one JSON line via
-- rcon.print. Args are JSON: /dev_screenshot {"path":"shots/a.png","zoom":0.5}

local function to_json(t)
  return helpers.table_to_json(t)
end

local function round(v)
  return math.floor(v * 1000 + 0.5) / 1000
end

local function players_info()
  local out = {}
  for _, p in pairs(game.players) do
    local info = {
      index = p.index,
      name = p.name,
      connected = p.connected,
      admin = p.admin,
      controller = p.controller_type,
      surface = p.surface and p.surface.name or nil,
    }
    local c = p.character
    if c and c.valid then
      info.character = {x = round(c.position.x), y = round(c.position.y), unit_number = c.unit_number}
    end
    out[#out + 1] = info
  end
  return out
end

-- args.player (index or name), else the first connected player.
local function target_player(args)
  if args.player ~= nil then return game.get_player(args.player) end
  for _, p in pairs(game.connected_players) do return p end
  return nil
end

local function safe_path(path)
  return type(path) == "string" and path ~= "" and not path:find("%.%.") and path:sub(1, 1) ~= "/"
end

local function test_character()
  local c = storage.test_character
  if c and c.valid then return c end
  return nil
end

local function character_info(c)
  if not c then return nil end
  return {unit_number = c.unit_number, x = round(c.position.x), y = round(c.position.y),
          surface = c.surface.name, health = c.health}
end

local handlers = {}

handlers.dev_ping = function(args)
  return {tick = game.tick, paused = game.tick_paused, players = players_info(),
          test_character = character_info(test_character())}
end

-- {x?, y?}: a player-less character entity for server-only tests (no test client can join while
-- the player's Steam copy of Factorio is running). Returns the existing one if still valid.
handlers.dev_character = function(args)
  local c = test_character()
  if not c then
    local surface = game.surfaces["nauvis"]
    local want = {x = tonumber(args.x) or 0, y = tonumber(args.y) or 0}
    local pos = surface.find_non_colliding_position("character", want, 32, 0.5)
    if not pos then return {ok = false, error = "no_position"} end
    c = surface.create_entity{name = "character", position = pos, force = "player"}
    if not c then return {ok = false, error = "create_failed"} end
    storage.test_character = c
  end
  return {character = character_info(c)}
end

-- {path, player?, zoom?, position?={x,y}, resolution?={x,y}, show_gui?}
-- The file is written only by the client that renders it (by_player): <client write-data>/script-output/<path>.
handlers.dev_screenshot = function(args)
  if not safe_path(args.path) then return {ok = false, error = "bad_args", detail = "path"} end
  local player = target_player(args)
  if not (player and player.connected) then return {ok = false, error = "no_player"} end
  local res = args.resolution or {x = 1280, y = 720}
  game.take_screenshot{
    player = player,
    by_player = player,
    surface = player.surface,
    position = args.position,
    zoom = args.zoom or 1,
    resolution = {x = res.x or res[1], y = res.y or res[2]},
    path = args.path,
    show_gui = args.show_gui or false,
    force_render = true,
  }
  game.set_wait_for_screenshots_to_finish()
  return {path = args.path, player = player.index, tick = game.tick}
end

-- {what="players"|"entities", radius?=16, player?, file?}; writes JSON with helpers.write_file to the
-- server's script-output (for_player 0) when file is given; always returns the data too.
handlers.dev_dump = function(args)
  local data
  if args.what == "players" then
    data = players_info()
  elseif args.what == "entities" then
    -- around args.player, else the test character, else the origin of nauvis
    local centre = test_character()
    if args.player ~= nil or not centre then centre = target_player(args) end
    local surface = centre and centre.surface or game.surfaces["nauvis"]
    local p = centre and centre.position or {x = 0, y = 0}
    local r = math.min(tonumber(args.radius) or 16, 64)
    data = {}
    for _, e in pairs(surface.find_entities_filtered{
      area = {{p.x - r, p.y - r}, {p.x + r, p.y + r}}}) do
      data[#data + 1] = {name = e.name, type = e.type, x = round(e.position.x), y = round(e.position.y),
                         unit_number = e.unit_number}
    end
  else
    return {ok = false, error = "bad_args", detail = "what must be players or entities"}
  end
  if args.file ~= nil then
    if not safe_path(args.file) then return {ok = false, error = "bad_args", detail = "file"} end
    helpers.write_file(args.file, to_json(data), false, 0)
  end
  return {what = args.what, data = data, file = args.file}
end

-- Player stand-ins for the server-only harness, through claude-autopilot's test interface (which
-- that mod adds only when this mod is active). They run the same code as the GUI's Take over
-- button and the linked custom inputs. player_index defaults to 0 (no such player).
local AUTOPILOT = "claude-autopilot-test"

local function autopilot_interface()
  return remote.interfaces[AUTOPILOT] ~= nil
end

-- {objective, player_index?}
handlers.dev_take_over = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  local res = remote.call(AUTOPILOT, "take_over", tonumber(args.player_index) or 0, args.objective)
  if not res.ok then return {ok = false, error = res.error} end
  return {run_id = res.run_id}
end

-- {player_index?}: as if that player pressed a movement / build / mine / shoot key.
handlers.dev_press_input = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  remote.call(AUTOPILOT, "press_input", tonumber(args.player_index) or 0)
  return {}
end

-- {msg}: writes to the server's factorio-current.log.
handlers.dev_log = function(args)
  log("[dev_log] " .. tostring(args.msg))
  return {}
end

for name, fn in pairs(handlers) do
  commands.add_command(name, "autopilot-devtools (RCON only)", function(cmd)
    if cmd.player_index ~= nil then
      local p = game.get_player(cmd.player_index)
      if p then p.print(to_json({ok = false, error = "rcon_only"})) end
      return
    end
    local args = {}
    local param = cmd.parameter
    if param ~= nil and not param:match("^%s*$") then
      local ok, t = pcall(helpers.json_to_table, param)
      if not ok or type(t) ~= "table" then
        rcon.print(to_json({ok = false, error = "bad_args", detail = tostring(param)}))
        return
      end
      args = t
    end
    local ok, res = pcall(fn, args)
    if not ok then
      res = {ok = false, error = "lua_error", detail = tostring(res)}
    elseif res.ok == nil then
      res.ok = true
    end
    rcon.print(to_json(res))
  end)
end
