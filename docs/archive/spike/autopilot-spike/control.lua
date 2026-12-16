-- Throwaway assumption-check mod. Not product code.
-- Every command replies with one line of JSON (rcon.print; also player.print when typed in chat).
-- Args are JSON: /spike_walk {"dir":"north","ticks":120}

local LOG_MAX = 2000

local function init_storage()
  storage.log = storage.log or {}
  -- storage.task: nil or {kind="walk"|"mine", hold=bool, remaining=int, player_index=int, ...}
end

script.on_init(init_storage)
script.on_configuration_changed(init_storage)

local function log_entry(e)
  local log = storage.log
  if not log then
    storage.log = {}
    log = storage.log
  end
  log[#log + 1] = e
  while #log > LOG_MAX do
    table.remove(log, 1)
  end
end

local function reply(cmd, t)
  local s = helpers.table_to_json(t)
  if rcon then rcon.print(s) end
  if cmd and cmd.player_index then
    local p = game.get_player(cmd.player_index)
    if p then p.print(s) end
  end
end

local function parse_args(cmd)
  local p = cmd.parameter
  if p == nil or p:match("^%s*$") then return {} end
  local ok, t = pcall(helpers.json_to_table, p)
  if not ok or type(t) ~= "table" then return nil end
  return t
end

-- The player to act on: args.player (index), else the chat caller, else the first connected player.
local function target_player(cmd, args)
  if args.player then return game.get_player(args.player) end
  if cmd.player_index then return game.get_player(cmd.player_index) end
  for _, p in pairs(game.connected_players) do return p end
  return game.get_player(1)
end

local function round(v)
  return math.floor(v * 1000 + 0.5) / 1000
end

local function pos_of(p)
  return {x = round(p.x), y = round(p.y)}
end

local function add_command(name, help, fn)
  commands.add_command(name, help, function(cmd)
    local args = parse_args(cmd)
    if args == nil then
      reply(cmd, {ok = false, error = "bad_args", detail = tostring(cmd.parameter)})
      return
    end
    local ok, res = pcall(fn, cmd, args)
    if not ok then
      reply(cmd, {ok = false, error = "lua_error", detail = tostring(res)})
      return
    end
    if res ~= nil then
      if res.ok == nil then res.ok = true end
      reply(cmd, res)
    end
  end)
end

local function need_character(cmd, args)
  local player = target_player(cmd, args)
  if not (player and player.valid) then return nil, nil, {ok = false, error = "no_player"} end
  local c = player.character
  if not (c and c.valid) then return player, nil, {ok = false, error = "no_character"} end
  return player, c, nil
end

-- Which object the state is set on: the LuaPlayer (default) or the LuaEntity character.
local function control_of(player, character, args)
  if args.on == "character" then return character end
  return player
end

------------------------------------------------------------------------------
-- Pause / tick

add_command("spike_pause", "spike: pause the game tick", function()
  game.tick_paused = true
  return {tick_paused = game.tick_paused, tick = game.tick}
end)

add_command("spike_unpause", "spike: unpause the game tick", function()
  game.tick_paused = false
  return {tick_paused = game.tick_paused, tick = game.tick}
end)

add_command("spike_tick", "spike: print game.tick", function()
  return {tick = game.tick, tick_paused = game.tick_paused}
end)

------------------------------------------------------------------------------
-- Per-tick tasks (walk / mine), one at a time

local function stop_task(reason)
  local task = storage.task
  if not task then return nil end
  storage.task = nil
  local player = game.get_player(task.player_index)
  if player and player.valid and player.character and player.character.valid then
    local ctl = (task.on == "character") and player.character or player
    if task.kind == "walk" then
      ctl.walking_state = {walking = false, direction = task.direction}
    elseif task.kind == "mine" then
      ctl.mining_state = {mining = false}
    end
  end
  log_entry({kind = "task_end", task = task.kind, hold = task.hold, reason = reason, tick = game.tick})
  return task
end

local function apply_task(task, ctl)
  if task.kind == "walk" then
    ctl.walking_state = {walking = true, direction = task.direction}
  elseif task.kind == "mine" then
    if task.select then
      local player = game.get_player(task.player_index)
      player.update_selected_entity(task.position)
    end
    ctl.mining_state = {mining = true, position = task.position}
  end
end

script.on_event(defines.events.on_tick, function(event)
  local task = storage.task
  if not task then return end
  local player = game.get_player(task.player_index)
  if not (player and player.valid and player.character and player.character.valid) then
    stop_task("no_character")
    return
  end
  local c = player.character
  local ctl = (task.on == "character") and c or player
  if task.hold then apply_task(task, ctl) end
  local ws = ctl.walking_state
  local ms = ctl.mining_state
  local e = {
    kind = "pos",
    task = task.kind,
    hold = task.hold,
    tick = event.tick,
    pos = pos_of(c.position),
    walking = ws and ws.walking or false,
    walk_dir = ws and ws.direction,
    mining = ms and ms.mining or false,
  }
  if task.kind == "mine" then
    -- 2.1 moved mining_progress onto LuaControl; 2.0 had character_mining_progress.
    local ok, mp = pcall(function() return ctl.mining_progress end)
    if not ok or mp == nil then
      ok, mp = pcall(function() return player.character_mining_progress end)
    end
    e.mining_progress = round((ok and mp) or 0)
    local sel = player.selected
    e.selected = sel and sel.valid and sel.name or nil
    e.target_valid = task.target and task.target.valid or false
    e.wood = player.get_item_count("wood")
  end
  log_entry(e)
  task.remaining = task.remaining - 1
  if task.remaining <= 0 then stop_task("ticks_done") end
end)

local function start_task(cmd, args, kind, hold)
  local player, c, err = need_character(cmd, args)
  if err then return err end
  local ticks = tonumber(args.ticks) or 120
  if storage.task then stop_task("replaced") end
  local task = {
    kind = kind,
    hold = hold,
    on = args.on,
    remaining = ticks,
    player_index = player.index,
    started_tick = game.tick,
  }
  local res = {kind = kind, hold = hold, ticks = ticks, tick = game.tick,
               tick_paused = game.tick_paused, pos = pos_of(c.position)}
  if kind == "walk" then
    local d = defines.direction[args.dir or "north"]
    if d == nil then return {ok = false, error = "bad_args", detail = "dir must be a defines.direction name"} end
    task.direction = d
    res.direction = d
  else
    if args.x == nil or args.y == nil then return {ok = false, error = "bad_args", detail = "x and y required"} end
    task.position = {x = tonumber(args.x), y = tonumber(args.y)}
    task.select = (args.select ~= false)
    local found = c.surface.find_entities_filtered{position = task.position, radius = 1,
      type = {"tree", "simple-entity", "resource"}}
    local target = found[1]
    if target then
      task.target = target
      res.target = {name = target.name, type = target.type, position = pos_of(target.position)}
      res.can_reach_entity = player.can_reach_entity(target)
    end
    res.wood_before = player.get_item_count("wood")
  end
  storage.task = task
  -- Set the state once now, in the command's tick. The hold variant re-asserts it every tick.
  apply_task(task, control_of(player, c, args))
  local ctl = control_of(player, c, args)
  res.walking_state_after_set = ctl.walking_state
  res.mining_state_after_set = ctl.mining_state
  log_entry({kind = "task_start", task = kind, hold = hold, tick = game.tick, pos = pos_of(c.position)})
  return res
end

add_command("spike_walk", "spike: set walking_state once, log position for N ticks", function(cmd, args)
  return start_task(cmd, args, "walk", false)
end)
add_command("spike_walk_hold", "spike: re-assert walking_state every tick for N ticks", function(cmd, args)
  return start_task(cmd, args, "walk", true)
end)
add_command("spike_mine", "spike: set mining_state once, log for N ticks", function(cmd, args)
  return start_task(cmd, args, "mine", false)
end)
add_command("spike_mine_hold", "spike: re-assert mining_state every tick for N ticks", function(cmd, args)
  return start_task(cmd, args, "mine", true)
end)

add_command("spike_stop", "spike: stop the current walk/mine task and clear its state", function()
  local t = stop_task("stopped")
  return {stopped = t ~= nil, tick = game.tick}
end)

------------------------------------------------------------------------------
-- Build from cursor

local function counts(player, inv, item)
  local cs = player.cursor_stack
  local cursor = 0
  if cs and cs.valid_for_read and cs.name == item then cursor = cs.count end
  local in_inv = inv.get_item_count(item)
  return {inventory = in_inv, cursor = cursor, total = in_inv + cursor}
end

add_command("spike_build", "spike: pick item from inventory into cursor, build_from_cursor", function(cmd, args)
  local player, c, err = need_character(cmd, args)
  if err then return err end
  local item = args.item or "wooden-chest"
  if args.x == nil or args.y == nil then return {ok = false, error = "bad_args", detail = "x and y required"} end
  local position = {x = tonumber(args.x), y = tonumber(args.y)}
  local direction = defines.direction[args.dir or "north"]
  local proto = prototypes.item[item]
  if not proto then return {ok = false, error = "bad_args", detail = "unknown item " .. tostring(item)} end
  local place = proto.place_result
  if not place then return {ok = false, error = "bad_args", detail = item .. " has no place_result"} end

  local inv = player.get_main_inventory()
  local res = {item = item, entity = place.name, position = position, tick = game.tick,
               character_pos = pos_of(c.position)}
  local dx, dy = position.x - c.position.x, position.y - c.position.y
  res.distance = round(math.sqrt(dx * dx + dy * dy))
  res.build_distance = player.build_distance
  player.clear_cursor()
  res.before = counts(player, inv, item)

  local stack = inv.find_item_stack(item)
  if not stack then
    res.ok = false
    res.error = "no_item_in_inventory"
    return res
  end
  -- Move the real stack from the inventory into the hand; nothing is created.
  res.transferred = player.cursor_stack.transfer_stack(stack)
  res.in_cursor = counts(player, inv, item)

  res.can_place_entity = player.can_place_entity{name = place.name, position = position, direction = direction}
  res.can_build_from_cursor = player.can_build_from_cursor{position = position, direction = direction}

  local ok, e = pcall(function()
    player.build_from_cursor{position = position, direction = direction}
  end)
  res.build_call_ok = ok
  if not ok then res.build_error = tostring(e) end

  res.after_build = counts(player, inv, item)
  local built = c.surface.find_entities_filtered{name = place.name, position = position, radius = 0.6}
  res.entity_at_position = built[1] ~= nil
  if built[1] then res.entity_position = pos_of(built[1].position) end

  player.clear_cursor()
  res.after_clear = counts(player, inv, item)
  res.consumed = res.before.total - res.after_clear.total
  log_entry({kind = "build", tick = game.tick, item = item, consumed = res.consumed,
             entity_at_position = res.entity_at_position})
  return res
end)

------------------------------------------------------------------------------
-- Where am I: position, reach, nearest trees, item counts used by the checklist

add_command("spike_where", "spike: character position, reach and nearby trees", function(cmd, args)
  local player, c, err = need_character(cmd, args)
  if err then return err end
  local trees = c.surface.find_entities_filtered{position = c.position, radius = 20, type = "tree"}
  local cp = c.position
  table.sort(trees, function(a, b)
    local ax, ay, bx, by = a.position.x - cp.x, a.position.y - cp.y, b.position.x - cp.x, b.position.y - cp.y
    return ax * ax + ay * ay < bx * bx + by * by
  end)
  local near = {}
  for i = 1, math.min(5, #trees) do
    local t = trees[i]
    local dx, dy = t.position.x - cp.x, t.position.y - cp.y
    near[#near + 1] = {name = t.name, position = pos_of(t.position),
                       distance = round(math.sqrt(dx * dx + dy * dy)),
                       can_reach = player.can_reach_entity(t)}
  end
  return {
    tick = game.tick, tick_paused = game.tick_paused, player_index = player.index,
    pos = pos_of(cp),
    build_distance = player.build_distance, reach_distance = player.reach_distance,
    resource_reach_distance = player.resource_reach_distance,
    wood = player.get_item_count("wood"), wooden_chest = player.get_item_count("wooden-chest"),
    trees = near,
  }
end)

------------------------------------------------------------------------------
-- Chat guard and log

add_command("spike_chat_guard", "spike: print event.player_index (nil from RCON)", function(cmd)
  return {player_index = cmd.player_index, player_index_is_nil = (cmd.player_index == nil), tick = game.tick}
end)

add_command("spike_log", "spike: print and clear storage.log", function(cmd, args)
  local log = storage.log or {}
  if not args.keep then storage.log = {} end
  return {count = #log, log = log, tick = game.tick, task_active = storage.task ~= nil}
end)

------------------------------------------------------------------------------
-- Linked custom inputs

local input_names = {
  "spike-move-up", "spike-move-down", "spike-move-left", "spike-move-right",
  "spike-build", "spike-mine", "spike-shoot",
}
for _, name in ipairs(input_names) do
  script.on_event(name, function(event)
    log_entry({kind = "input", input = event.input_name, tick = event.tick, player_index = event.player_index})
  end)
end
