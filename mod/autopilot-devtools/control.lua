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
local respawn_tick -- the respawn emulation (below), from on_tick

handlers.dev_ping = function(args)
  local r = storage.dev_respawn
  return {tick = game.tick, paused = game.tick_paused, players = players_info(),
          test_character = character_info(test_character()), respawn_at = r and r.tick or nil}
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
    -- a pending respawn (below) is replaced by this character
    storage.dev_respawn = nil
    if remote.interfaces["claude-autopilot-test"] then
      remote.call("claude-autopilot-test", "set_character", c)
    end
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

-- {objective, player_index?, model?, effort?, pause_while_thinking?}: model / effort as the
-- window's drop-downs, pause_while_thinking as its checkbox would send them with Take over (all
-- left out: no choice).
handlers.dev_take_over = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  -- The test character stands in for the run's character (there is no player on the server).
  local res = remote.call(AUTOPILOT, "take_over", tonumber(args.player_index) or 0, args.objective,
                          test_character(),
                          (args.model or args.effort or args.pause_while_thinking ~= nil)
                            and {model = args.model, effort = args.effort,
                                 pause_while_thinking = args.pause_while_thinking} or nil)
  if not res.ok then return {ok = false, error = res.error} end
  return {run_id = res.run_id}
end

-- {player_index?}: as if that player pressed a movement / build / mine / shoot key.
handlers.dev_press_input = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  remote.call(AUTOPILOT, "press_input", tonumber(args.player_index) or 0)
  return {}
end

------------------------------------------------------------------------------ test-character helpers
-- Test tooling only: these move the TEST character and place / remove obstacles so in-game tests
-- can set up a situation. The real mod never does any of this.

local function need_test_character()
  local c = test_character()
  if not c then error("no test character (dev_character first)") end
  return c
end

local function pos_of(p) return {x = p.x, y = p.y} end

-- below (charting): chart an area / around the test character when it moved
local chart_box, follow_chart
-- below (judges): the science checks' end samples, every tick
local science_tick
-- below (copy check): the module io checks' samples, every few ticks
local io_tick

-- {x, y, raw?}: teleport the test character to the nearest free spot (raw: exactly there, even
-- where its box overlaps a building).
handlers.dev_teleport = function(args)
  local c = need_test_character()
  if args.raw then
    c.walking_state = {walking = false, direction = defines.direction.north}
    c.mining_state = {mining = false}
    c.teleport({x = args.x, y = args.y})
    return {position = pos_of(c.position)}
  end
  local pos = c.surface.find_non_colliding_position("character", {x = args.x, y = args.y}, 16, 0.25)
  if not pos then return {ok = false, error = "no_position"} end
  c.walking_state = {walking = false, direction = defines.direction.north}
  c.mining_state = {mining = false}
  c.teleport(pos)
  follow_chart(false)
  return {position = pos_of(c.position)}
end

-- {surface?, x?, y?} | {back = true, x?, y?}: test tooling (the logistics lane): the test
-- character stands on another surface, as a player who travelled there would (the rocket trip
-- itself is test_ingame_space_travel's). The surface (default "ap-away") is made and its chunks
-- around (0, 0) generated when missing; back: onto nauvis. The character is teleported there,
-- or, where the game will not teleport it across surfaces, replaced by a new one there with its
-- main inventory, armour, guns and ammo moved over (as drop_test_character's copy). claude-
-- autopilot's test interface is told the new character. -> {surface, position, replaced}
handlers.dev_away = function(args)
  local c = need_test_character()
  local s
  if args.back then
    s = game.surfaces["nauvis"]
  else
    local name = args.surface or "ap-away"
    s = game.surfaces[name] or game.create_surface(name)
    s.request_to_generate_chunks({0, 0}, 2)
    s.force_generate_chunk_requests()
  end
  local want = {x = tonumber(args.x) or 0, y = tonumber(args.y) or 0}
  local pos = s.find_non_colliding_position("character", want, 32, 0.5) or want
  c.walking_state = {walking = false, direction = defines.direction.north}
  c.mining_state = {mining = false}
  local ok = pcall(function() return c.teleport(pos, s) end)
  local replaced = false
  if not ok or c.surface ~= s then
    local n = s.create_entity{name = "character", position = pos, force = c.force}
    if not n then return {ok = false, error = "create_failed"} end
    for _, idx in ipairs({defines.inventory.character_armor, defines.inventory.character_guns,
                          defines.inventory.character_ammo, defines.inventory.character_main}) do
      local from, to = c.get_inventory(idx), n.get_inventory(idx)
      if from and to then
        for i = 1, math.min(#from, #to) do
          if from[i].valid_for_read then to[i].transfer_stack(from[i]) end
        end
      end
    end
    c.destroy()
    storage.test_character = n
    if autopilot_interface() then remote.call(AUTOPILOT, "set_character", n) end
    c, replaced = n, true
  end
  return {surface = c.surface.name, position = pos_of(c.position), replaced = replaced}
end

-- The test character's control state, for checks the protocol doesn't expose.
handlers.dev_state = function(args)
  local c = need_test_character()
  local sel = c.selected
  return {tick = game.tick, paused = game.tick_paused, position = pos_of(c.position),
          walking_state = c.walking_state, mining_state = c.mining_state,
          mining_progress = c.mining_progress,
          selected = sel and {name = sel.name, position = pos_of(sel.position)} or nil,
          wood = c.get_item_count("wood")}
end

local function by_distance(list, p)
  table.sort(list, function(a, b)
    local ax, ay, bx, by = a.position.x - p.x, a.position.y - p.y, b.position.x - p.x, b.position.y - p.y
    return ax * ax + ay * ay < bx * bx + by * by
  end)
  return list
end

-- A strip `length` tiles east of `p`, 3 tiles wide, with no entities and no water.
local function clear_strip(surface, p, length)
  local area = {{p.x - 1, p.y - 1.5}, {p.x + length + 1, p.y + 1.5}}
  if surface.count_entities_filtered{area = area, type = "character", invert = true} > 0 then return false end
  return surface.count_tiles_filtered{area = area, collision_mask = "water_tile"} == 0
end

-- {what = "trees"|"water"|"open"|"shore_line"|"ore_area", radius?=128, n?=5, length?=25}, around the test
-- character.
--   trees: nearest trees with products and mining_time;
--   water: nearest water tile with water all around it (radius 3), and the nearest dry spot to it;
--   open:  nearest spot with a clear strip `length` tiles east (no entities, no water).
handlers.dev_find = function(args)
  local c = need_test_character()
  local s, p = c.surface, c.position
  local r = tonumber(args.radius) or 128
  if args.what == "trees" then
    local trees = by_distance(s.find_entities_filtered{position = p, radius = r, type = "tree"}, p)
    local out = {}
    for i = 1, math.min(#trees, tonumber(args.n) or 5) do
      local t = trees[i]
      local mp = t.prototype.mineable_properties
      local wood = 0
      for _, pr in pairs(mp.products or {}) do if pr.name == "wood" then wood = wood + (pr.amount or 0) end end
      out[#out + 1] = {name = t.name, position = pos_of(t.position), mining_time = mp.mining_time,
                       wood = wood, unit_number = t.unit_number}
    end
    return {trees = out, character_mining_speed = c.prototype.mining_speed}
  elseif args.what == "water" then
    local tiles = s.find_tiles_filtered{position = p, radius = r, collision_mask = "water_tile"}
    local best, best_d
    for _, t in pairs(tiles) do
      local tp = {x = t.position.x + 0.5, y = t.position.y + 0.5}
      local dx, dy = tp.x - p.x, tp.y - p.y
      local d = dx * dx + dy * dy
      if (best_d == nil or d < best_d) and
         s.count_tiles_filtered{position = tp, radius = 3, collision_mask = "water_tile", invert = true} == 0 then
        best, best_d = tp, d
      end
    end
    if not best then return {ok = false, error = "no_water"} end
    local shore = s.find_non_colliding_position("character", best, 40, 0.5)
    return {water = best, shore = shore and pos_of(shore) or nil}
  elseif args.what == "shore_line" then
    -- A straight line of 1x1 tiles towards water: from `from`, `dry` (default 6) free dry tiles,
    -- then at least `wet` (default 3) water tiles, ending at `to` (in the water). Searched from
    -- the nearest lake's deep water tile outwards in the four directions.
    local dry, wet = tonumber(args.dry) or 6, tonumber(args.wet) or 3
    local tiles = s.find_tiles_filtered{position = p, radius = r, collision_mask = "water_tile"}
    local function water(x, y)
      return s.count_tiles_filtered{area = {{x - 0.4, y - 0.4}, {x + 0.4, y + 0.4}},
                                    collision_mask = "water_tile"} > 0
    end
    local function free(x, y)
      return s.count_entities_filtered{area = {{x - 0.5, y - 0.5}, {x + 0.5, y + 0.5}}} == 0
    end
    table.sort(tiles, function(a, b)
      local ax, ay = a.position.x - p.x, a.position.y - p.y
      local bx, by = b.position.x - p.x, b.position.y - p.y
      return ax * ax + ay * ay < bx * bx + by * by
    end)
    for n, t in ipairs(tiles) do
      if n > 400 then break end
      local wx, wy = t.position.x + 0.5, t.position.y + 0.5
      for _, d in ipairs({{1, 0}, {-1, 0}, {0, 1}, {0, -1}}) do
        -- from the water tile walk outwards (direction -d) to the shore
        local k = 0
        while k < 20 and water(wx - d[1] * k, wy - d[2] * k) do k = k + 1 end
        if k >= wet and k < 20 then
          local ok = true
          for j = k, k + dry - 1 do
            local x, y = wx - d[1] * j, wy - d[2] * j
            if water(x, y) or not free(x, y) then ok = false break end
          end
          -- and room beside the line for the character to walk
          for j = k, k + dry - 1 do
            for _, side in ipairs({-2, 2}) do
              local x, y = wx - d[1] * j + d[2] * side, wy - d[2] * j + d[1] * side
              if ok and water(x, y) then ok = false end
            end
          end
          if ok then
            local from = {x = wx - d[1] * (k + dry - 1), y = wy - d[2] * (k + dry - 1)}
            local shore = {x = wx - d[1] * (k - 1), y = wy - d[2] * (k - 1)}
            return {from = from, to = {x = wx, y = wy}, first_water = shore, dry = dry,
                    wet = k}
          end
        end
      end
    end
    return {ok = false, error = "no_shore_line"}
  elseif args.what == "ore_area" then
    -- {name = "iron-ore", w, h, margin? = 2}: the nearest w x h tile rectangle wholly on ore
    -- `name` with nothing but resources (and the character) on it or within `margin` tiles, and
    -- no water there. Returns left_top (a tile corner) and the tile count.
    local name, w, h = args.name or "iron-ore", tonumber(args.w) or 4, tonumber(args.h) or 4
    local margin = tonumber(args.margin) or 2
    local ores = by_distance(s.find_entities_filtered{position = p, radius = r, name = name}, p)
    for n, o in ipairs(ores) do
      if n > 3000 then break end
      local x0, y0 = math.floor(o.position.x), math.floor(o.position.y)
      local ok = s.count_entities_filtered{area = {{x0 + 0.1, y0 + 0.1}, {x0 + w - 0.1, y0 + h - 0.1}},
                                           name = name} == w * h
      if ok then
        local area = {{x0 - margin, y0 - margin}, {x0 + w + margin, y0 + h + margin}}
        ok = s.count_entities_filtered{area = area, type = {"resource", "character"}, invert = true} == 0
             and s.count_tiles_filtered{area = area, collision_mask = "water_tile"} == 0
      end
      if ok then return {left_top = {x = x0, y = y0}, w = w, h = h} end
    end
    return {ok = false, error = "no_ore_area"}
  elseif args.what == "open" then
    local length = tonumber(args.length) or 25
    for ring = 0, 8 do
      for dx = -ring, ring do
        for dy = -ring, ring do
          if math.max(math.abs(dx), math.abs(dy)) == ring then
            local q = {x = math.floor(p.x) + 0.5 + dx * 8, y = math.floor(p.y) + 0.5 + dy * 8}
            if clear_strip(s, q, length) then return {start = q, goal = {x = q.x + length - 5, y = q.y}} end
          end
        end
      end
    end
    return {ok = false, error = "no_open_ground"}
  elseif args.what == "clear_area" then
    -- {w, h}: the nearest w x h tile rectangle (left_top a tile corner, searched in steps of 8
    -- around the character) with no entity on it but resources and the character, and no water.
    local w, h = tonumber(args.w) or 16, tonumber(args.h) or 16
    for ring = 0, 16 do
      for dx = -ring, ring do
        for dy = -ring, ring do
          if math.max(math.abs(dx), math.abs(dy)) == ring then
            local x0, y0 = math.floor(p.x) + dx * 8, math.floor(p.y) + dy * 8
            local area = {{x0, y0}, {x0 + w, y0 + h}}
            if s.count_entities_filtered{area = area, type = {"resource", "character"},
                                         invert = true} == 0 and
               s.count_tiles_filtered{area = area, collision_mask = "water_tile"} == 0 then
              return {left_top = {x = x0, y = y0}, w = w, h = h}
            end
          end
        end
      end
    end
    return {ok = false, error = "no_clear_area"}
  end
  return {ok = false, error = "bad_args",
          detail = "what must be trees, water, open, shore_line, ore_area or clear_area"}
end

-- {name, positions = [{x, y}, ...], power_production? (an electric-energy-interface: J per tick),
-- force? = "player" | "neutral" (neutral: e.g. the crash site's wrecks), contents? = {item = count}
-- (inserted into each placed entity, e.g. a wreck that holds items)}: create obstacle entities.
-- Returns unit_numbers.
handlers.dev_place = function(args)
  local s = game.surfaces["nauvis"]
  local force = args.force or "player"
  if force ~= "player" and force ~= "neutral" then
    return {ok = false, error = "bad_args", detail = "force must be player or neutral"}
  end
  local placed = {}
  for _, q in ipairs(args.positions or {}) do
    local e = s.create_entity{name = args.name, position = {x = q.x, y = q.y}, force = force}
    if e and args.power_production and e.name == "electric-energy-interface" then
      e.power_production = args.power_production  -- script power for a test rig
      e.power_usage = 0
    end
    if e and type(args.contents) == "table" then
      for item, n in pairs(args.contents) do e.insert{name = item, count = n} end
    end
    if e then placed[#placed + 1] = e.unit_number end
  end
  return {unit_numbers = placed}
end

-- The entity with unit number u: get_entity_by_unit_number only finds prototypes with the
-- get-by-unit-number flag (not a stone furnace), so search the player force's entities otherwise.
local function by_unit(u)
  local e = game.get_entity_by_unit_number(u)
  if e and e.valid then return e end
  for _, f in pairs(game.surfaces["nauvis"].find_entities_filtered{force = "player"}) do
    if f.unit_number == u then return f end
  end
  -- dev_place {force = "neutral"}: wrecks (not the trees and rocks, which have no unit number)
  for _, f in pairs(game.surfaces["nauvis"].find_entities_filtered{
      force = "neutral", type = {"simple-entity-with-owner", "container"}}) do
    if f.unit_number == u then return f end
  end
  return nil
end

-- {unit_numbers = [...]}: remove what dev_place (or a test's place) created.
handlers.dev_remove = function(args)
  local n = 0
  for _, u in ipairs(args.unit_numbers or {}) do
    local e = by_unit(u)
    if e and e.valid then e.destroy() n = n + 1 end
  end
  return {removed = n}
end

-- A large test factory for the watchers' scale tests (never in a player's game): a grid of 4x4
-- cells from (x0, y0), `cols` wide, rows j0..j1-1, five entities per cell: a furnace (fuelled
-- unless its cell is in `down` = [{i, j}]), an assembling machine or a gun turret (with ammo) in
-- place of the furnace on some cells, an inserter, two belts and a pole. The ground is made
-- concrete and cleared of trees and rocks first, so everything is placed. Returns {created, ...}.
handlers.dev_big_factory = function(args)
  local s = game.surfaces["nauvis"]
  local x0, y0 = math.floor(args.x0 or 4000), math.floor(args.y0 or 4000)
  local cols, j0, j1 = math.floor(args.cols or 100), math.floor(args.j0 or 0), math.floor(args.j1 or 100)
  local down = {}
  for _, c in ipairs(args.down or {}) do down[c.i .. "," .. c.j] = true end
  local area = {{x0 - 1, y0 + 4 * j0 - 1}, {x0 + 4 * cols + 1, y0 + 4 * j1 + 1}}
  if args.prepare ~= false then
    s.request_to_generate_chunks({x0 + 2 * cols, y0 + 2 * (j1 + j0)},
                                 math.ceil(math.max(cols, j1 - j0) / 8) + 2)
    s.force_generate_chunk_requests()
    for _, e in pairs(s.find_entities_filtered{area = area}) do
      if e.valid and e.type ~= "character" and e.force.name ~= "player" then e.destroy() end
    end
    -- no enemies near it (worms and spawners would shoot the buildings and flood the events)
    local wide = {{area[1][1] - 250, area[1][2] - 250}, {area[2][1] + 250, area[2][2] + 250}}
    for _, e in pairs(s.find_entities_filtered{area = wide, force = "enemy"}) do
      if e.valid then e.destroy() end
    end
    local tiles = {}
    for y = area[1][2], area[2][2] do
      for x = area[1][1], area[2][1] do tiles[#tiles + 1] = {name = "concrete", position = {x, y}} end
    end
    s.set_tiles(tiles)
  end
  local n, furnaces, down_n = 0, 0, 0
  local function make(name, x, y, dir)
    local e = s.create_entity{name = name, position = {x, y}, force = "player",
                              direction = dir or defines.direction.north}
    if e then n = n + 1 end
    return e
  end
  for j = j0, j1 - 1 do
    for i = 0, cols - 1 do
      local bx, by = x0 + 4 * i, y0 + 4 * j
      local kind = (i + j) % 4
      if down[i .. "," .. j] then kind = 0 end
      local m
      if kind == 1 then
        make("assembling-machine-1", bx + 1.5, by + 1.5)
        make("small-electric-pole", bx + 3.5, by + 0.5)
        make("inserter", bx + 3.5, by + 1.5)
        make("transport-belt", bx + 3.5, by + 2.5)
        make("transport-belt", bx + 3.5, by + 3.5)
      elseif kind == 2 then
        m = make("gun-turret", bx + 1, by + 1)
        if m then m.insert{name = "firearm-magazine", count = 10} end
        make("small-electric-pole", bx + 2.5, by + 0.5)
        make("inserter", bx + 2.5, by + 1.5)
        make("transport-belt", bx + 3.5, by + 0.5)
        make("transport-belt", bx + 3.5, by + 1.5)
      else
        m = make("stone-furnace", bx + 1, by + 1)
        furnaces = furnaces + 1
        if m then
          if down[i .. "," .. j] then down_n = down_n + 1 else m.insert{name = "coal", count = 50} end
        end
        make("small-electric-pole", bx + 2.5, by + 0.5)
        make("inserter", bx + 2.5, by + 1.5)
        make("transport-belt", bx + 3.5, by + 0.5)
        make("transport-belt", bx + 3.5, by + 1.5)
      end
    end
  end
  if args.power ~= false and j0 == 0 then   -- a power source for the grid (so machines are not "down")
    make("medium-electric-pole", x0 - 2.5, y0 + 0.5)
    local eei = make("electric-energy-interface", x0 - 3, y0 + 3)
    if eei then
      eei.electric_buffer_size = 1e12
      eei.power_production = 1e9
      eei.power_usage = 0
    end
  end
  return {created = n, furnaces = furnaces, down = down_n}
end

-- {x0, y0, cols, j0, j1}: removes what dev_big_factory built there (entities of force player).
handlers.dev_big_factory_clear = function(args)
  local s = game.surfaces["nauvis"]
  local x0, y0 = math.floor(args.x0 or 4000), math.floor(args.y0 or 4000)
  local area = {{x0 - 1, y0 + 4 * (args.j0 or 0) - 1},
                {x0 + 4 * (args.cols or 100) + 1, y0 + 4 * (args.j1 or 100) + 1}}
  local n = 0
  for _, e in pairs(s.find_entities_filtered{area = area, force = "player"}) do
    if e.valid and e.type ~= "character" then e.destroy() n = n + 1 end
  end
  return {removed = n}
end

-- {unit_number, force?}: the building dies (entity.die(force), as if destroyed by that force:
-- on_entity_died fires). Test set-up for the "destroyed" game event and the judges' losses.
handlers.dev_kill = function(args)
  local e = by_unit(tonumber(args.unit_number) or 0)
  if not (e and e.valid) then return {ok = false, error = "bad_args", detail = "unit_number"} end
  if args.force then return {died = e.die(args.force) and true or false} end
  return {died = e.die() and true or false}
end

-- {technology, researched? = true, force? = "player"}: completes (or un-researches) a technology
-- at once (test set-up: research needs labs, power and science packs). Setting researched = true
-- raises on_research_finished (by_script). Returns the force's current research and queue.
handlers.dev_research = function(args)
  local f = game.forces[args.force or "player"]
  local t = f and f.technologies[tostring(args.technology)]
  if t == nil then return {ok = false, error = "bad_args", detail = "unknown technology"} end
  t.researched = args.researched ~= false
  local q = {}
  for _, x in pairs(f.research_queue or {}) do q[#q + 1] = x.name end
  return {technology = t.name, researched = t.researched,
          current = f.current_research and f.current_research.name or nil, queue = q}
end

------------------------------------------------------------------------------ placement measurements
-- Test tooling only (Task 1 of the hand-play plan): measure the "checked fallback" placement path
-- (can_place_entity + reach + item, then remove_item + create_entity) on the player-less test
-- character, and record which build events fire. The real mod never calls these.

local DIRS = {north = defines.direction.north, east = defines.direction.east,
              south = defines.direction.south, west = defines.direction.west}
local DIR_NAMES = {}
for k, v in pairs(DIRS) do DIR_NAMES[v] = k end

-- Build events seen during a dev_try_place call (they fire synchronously inside create_entity).
-- Every build event also tags the entity as built by the run (storage.dev_built: unit_number ->
-- tick), for dev_science_check's placed_by_run: claude-autopilot's place path raises one (the
-- player path's build_from_cursor: on_built_entity; the checked fallback: create_entity
-- {raise_built = true}: script_raised_built), while devtools' set-up (create_entity without
-- raise_built) and dev_revive_ghosts (revive without raise_revive) raise none. The test server
-- has no player, so nothing else builds there.
local capture = nil
local function on_build_event(name)
  return function(ev)
    local e = ev.entity
    if e and e.valid and e.unit_number then
      storage.dev_built = storage.dev_built or {}
      storage.dev_built[e.unit_number] = game.tick
    end
    if not capture then return end
    capture[#capture + 1] = {event = name, player_index = ev.player_index,
                             entity = e and e.valid and e.name or nil,
                             consumed_items = ev.consumed_items and #ev.consumed_items or nil}
  end
end
script.on_event(defines.events.on_built_entity, on_build_event("on_built_entity"))
script.on_event(defines.events.script_raised_built, on_build_event("script_raised_built"))

-- Distance from point p to the axis-aligned box b ({left_top, right_bottom}); 0 inside.
local function dist_to_box(p, b)
  local dx = math.max(b.left_top.x - p.x, 0, p.x - b.right_bottom.x)
  local dy = math.max(b.left_top.y - p.y, 0, p.y - b.right_bottom.y)
  return math.sqrt(dx * dx + dy * dy)
end

-- The collision box of prototype `proto` placed at `pos` facing `dir` (north/south or east/west).
local function placed_box(proto, pos, dir)
  local cb = proto.collision_box
  local x1, y1, x2, y2 = cb.left_top.x, cb.left_top.y, cb.right_bottom.x, cb.right_bottom.y
  if dir == defines.direction.east or dir == defines.direction.west then
    x1, y1, x2, y2 = -y2, x1, -y1, x2
  end
  return {left_top = {x = pos.x + x1, y = pos.y + y1}, right_bottom = {x = pos.x + x2, y = pos.y + y2}}
end

local function inv_counts(c)
  local out = {}
  for _, it in pairs(c.get_main_inventory().get_contents()) do
    out[it.name] = (out[it.name] or 0) + it.count
  end
  return out
end

-- {name, x, y, direction?, item?, create? = true, consume? = true, require_checks? = true,
--  opts? = {snap_to_grid, fast_replace, character (bool), create_build_effect_smoke, raise_built (default true), spill}}
-- Runs every check, then (if create and the checks pass, or require_checks=false) removes one item
-- from the test character and creates the entity. Reports each check, the result and the events.
handlers.dev_try_place = function(args)
  local c = need_test_character()
  local s = c.surface
  local name = args.name
  local proto = prototypes.entity[name]
  if not proto then return {ok = false, error = "bad_args", detail = "name"} end
  local item = args.item or name
  local dir = DIRS[args.direction or "north"]
  if dir == nil then return {ok = false, error = "bad_args", detail = "direction"} end
  local pos = {x = args.x, y = args.y}
  local box = placed_box(proto, pos, dir)
  local out = {
    collision_box = proto.collision_box,
    character = pos_of(c.position),
    build_distance = c.build_distance,
    dist_centre = round(math.sqrt((pos.x - c.position.x) ^ 2 + (pos.y - c.position.y) ^ 2)),
    dist_box = round(dist_to_box(c.position, box)),
    has_item = c.get_item_count(item),
    can_place = {},
  }
  for k, v in pairs(defines.build_check_type) do
    out.can_place[k] = s.can_place_entity{name = name, position = pos, direction = dir,
                                          force = c.force, build_check_type = v}
  end
  out.control_can_place = c.can_place_entity{name = name, position = pos, direction = dir}
  out.in_reach = out.dist_box <= c.build_distance
  local passes = out.can_place.manual and out.in_reach and out.has_item > 0
  out.checks_pass = passes
  if args.create == false or (args.require_checks ~= false and not passes) then return out end

  local before = inv_counts(c)
  local consumed = 0
  if args.consume ~= false and out.has_item > 0 then consumed = c.remove_item{name = item, count = 1} end
  local o = args.opts or {}
  local spec = {name = name, position = pos, direction = dir, force = c.force,
                raise_built = (o.raise_built ~= false)}
  if o.snap_to_grid ~= nil then spec.snap_to_grid = o.snap_to_grid end
  if o.fast_replace ~= nil then spec.fast_replace = o.fast_replace end
  if o.character then spec.character = c end
  if o.create_build_effect_smoke ~= nil then spec.create_build_effect_smoke = o.create_build_effect_smoke end
  if o.spill ~= nil then spec.spill = o.spill end
  capture = {}
  local ok, e = pcall(s.create_entity, spec)
  out.events = capture
  capture = nil
  if not ok then
    out.create_error = tostring(e)
  elseif e then
    out.created = {name = e.name, position = pos_of(e.position), direction = DIR_NAMES[e.direction] or e.direction,
                   unit_number = e.unit_number, force = e.force.name,
                   last_user = e.last_user and e.last_user.name or nil}
    if e.type == "mining-drill" then
      for k, v in pairs(defines.entity_status) do if v == e.status then out.created.status = k end end
    end
  else
    out.created = false
  end
  out.consumed = consumed
  local after = inv_counts(c)
  local delta = {}
  for k, v in pairs(after) do if v ~= (before[k] or 0) then delta[k] = v - (before[k] or 0) end end
  for k, v in pairs(before) do if after[k] == nil then delta[k] = -v end end
  out.inventory_delta = delta
  return out
end

-- {x, y, radius? = 12}: positions near (x, y) where an offshore pump passes the manual check, per
-- direction (tile centres; at most 3 per direction, nearest first).
-- {length? = 25, radius? = 120}: an offshore-pump spot (near the test character) whose outlet
-- leads onto `length` tiles of free dry land in a straight line. Probes with a temporary pump
-- (created and destroyed here: test set-up only). Returns {pump = {x, y, direction}, from, to}:
-- from = the outlet tile, to = length - 1 tiles further on.
handlers.dev_pump_line = function(args)
  local c = need_test_character()
  local s = c.surface
  local length = tonumber(args.length) or 25
  local r = tonumber(args.radius) or 120
  local tiles = s.find_tiles_filtered{position = c.position, radius = r,
                                      collision_mask = "water_tile"}
  table.sort(tiles, function(a, b)
    local ax, ay = a.position.x - c.position.x, a.position.y - c.position.y
    local bx, by = b.position.x - c.position.x, b.position.y - c.position.y
    return ax * ax + ay * ay < bx * bx + by * by
  end)
  local function free(x, y)
    return s.can_place_entity{name = "pipe-to-ground", position = {x, y}, force = "player",
                              build_check_type = defines.build_check_type.manual}
       and s.count_entities_filtered{area = {{x - 3, y - 3}, {x + 3, y + 3}},
                                     type = {"tree", "simple-entity"}} == 0
  end
  local tried = 0
  for _, t in ipairs(tiles) do
    for _, d in pairs(DIRS) do
      for ox = -1, 1 do
        for oy = -1, 1 do
          local q = {x = t.position.x + 0.5 + ox, y = t.position.y + 0.5 + oy}
          if s.can_place_entity{name = "offshore-pump", position = q, direction = d,
                                force = "player",
                                build_check_type = defines.build_check_type.manual} then
            tried = tried + 1
            local pump = s.create_entity{name = "offshore-pump", position = q, direction = d,
                                         force = "player"}
            local out = nil
            for _, pc in pairs(pump.get_fluid_box_pipe_connections(1) or {}) do
              if pc.connection_type == "normal" then out = pc.target_position end
            end
            local pp = {x = pump.position.x, y = pump.position.y}
            pump.destroy()
            if out then
              local ux, uy = out.x - pp.x, out.y - pp.y
              local n = math.max(math.abs(ux), math.abs(uy))
              ux, uy = ux / n, uy / n
              local ok = true
              for k = 0, length - 1 do
                if not free(out.x + ux * k, out.y + uy * k) then ok = false break end
              end
              if ok then
                return {pump = {x = pp.x, y = pp.y, direction = DIR_NAMES[d]},
                        from = {x = out.x, y = out.y},
                        to = {x = out.x + ux * (length - 1), y = out.y + uy * (length - 1)}}
              end
            end
            if tried > 300 then return {ok = false, error = "no_pump_line"} end
          end
        end
      end
    end
  end
  return {ok = false, error = "no_pump_line"}
end

handlers.dev_find_offshore = function(args)
  local s = game.surfaces["nauvis"]
  local r = tonumber(args.radius) or 12
  local cx, cy = math.floor(args.x), math.floor(args.y)
  local out = {}
  for dname, d in pairs(DIRS) do
    local hits = {}
    for dx = -r, r do
      for dy = -r, r do
        local q = {x = cx + dx + 0.5, y = cy + dy + 0.5}
        if s.can_place_entity{name = "offshore-pump", position = q, direction = d, force = "player",
                              build_check_type = defines.build_check_type.manual} then
          hits[#hits + 1] = {x = q.x, y = q.y, d = dx * dx + dy * dy}
        end
      end
    end
    table.sort(hits, function(a, b) return a.d < b.d end)
    out[dname] = {table.unpack(hits, 1, math.min(3, #hits))}
  end
  return {positions = out}
end

-- {name, x, y, direction?, item?}: claude-autopilot's honesty.can_place on the test character
-- (through its test interface), next to the game's own character.can_place_entity at the same
-- spot, for comparison. Changes nothing.
handlers.dev_can_place = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  local c = need_test_character()
  local dir = DIRS[args.direction or "north"]
  if dir == nil or not prototypes.entity[args.name] then return {ok = false, error = "bad_args"} end
  local res = remote.call(AUTOPILOT, "can_place", args.item or args.name, args.name, args.x, args.y,
                          dir)
  return {result = res.error or "ok", detail = res.detail, position = res.position,
          character_can_place = c.can_place_entity{name = args.name,
                                                   position = {x = args.x, y = args.y},
                                                   direction = dir}}
end

-- {items = {name = count, ...}, clear? = false}: set up the test character's main inventory.
handlers.dev_give = function(args)
  local c = need_test_character()
  local inv = c.get_main_inventory()
  if args.clear then inv.clear() end
  for name, count in pairs(args.items or {}) do
    if count > 0 then inv.insert{name = name, count = count} else inv.remove{name = name, count = -count} end
  end
  return {inventory = inv_counts(c)}
end

-- {clear? = false, set? = {armor = name, guns = {name,..}, ammo = {{name, count},..}}}: set up the
-- test character's armor, gun and ammo slots (set-up only); returns what the slots hold.
handlers.dev_slots = function(args)
  local c = need_test_character()
  local ids = {armor = defines.inventory.character_armor, guns = defines.inventory.character_guns,
               ammo = defines.inventory.character_ammo}
  if args.clear then
    for _, id in pairs(ids) do c.get_inventory(id).clear() end
  end
  local set = args.set or {}
  if set.armor then c.get_inventory(ids.armor).insert{name = set.armor, count = 1} end
  for i, g in ipairs(set.guns or {}) do c.get_inventory(ids.guns)[i].set_stack{name = g, count = 1} end
  for i, a in ipairs(set.ammo or {}) do
    c.get_inventory(ids.ammo)[i].set_stack{name = a[1], count = a[2]}
  end
  local out = {}
  for k, id in pairs(ids) do
    local inv, list = c.get_inventory(id), {}
    for i = 1, #inv do
      local st = inv[i]
      if st.valid_for_read then list[#list + 1] = {i, st.name, st.count} end
    end
    out[k] = list
  end
  return {slots = out}
end

-- {name, x, y, direction?, item?, player?}: the PLAYER path, for comparison with dev_try_place.
-- Moves the item's stack from the player's inventory into the cursor (remembering what the
-- cursor held), checks can_build_from_cursor, calls build_from_cursor, reports what was built,
-- the build events, last_user, the undo stack size and the inventory delta, then restores the
-- player's cursor. Needs a connected player (the player's own client).
handlers.dev_player_build = function(args)
  local p = target_player(args)
  if not (p and p.valid and p.character) then return {ok = false, error = "no_player"} end
  local name = args.name
  local proto = prototypes.entity[name]
  if not proto then return {ok = false, error = "bad_args", detail = "name"} end
  local item = args.item or name
  local dir = DIRS[args.direction or "north"]
  if dir == nil then return {ok = false, error = "bad_args", detail = "direction"} end
  local pos = {x = args.x, y = args.y}
  local c = p.character
  local inv = p.get_main_inventory()
  local cs = p.cursor_stack
  local prior = (cs and cs.valid_for_read) and {name = cs.name, count = cs.count} or nil
  local before = inv_counts(c)
  if prior then before[prior.name] = (before[prior.name] or 0) + prior.count end
  local undo = p.undo_redo_stack
  local undo_before = undo and undo.get_undo_item_count() or nil
  local out = {character = pos_of(c.position), build_distance = p.build_distance,
               dist_box = round(dist_to_box(c.position, placed_box(proto, pos, dir))),
               prior_cursor = prior}
  p.clear_cursor()
  local stack = inv.find_item_stack(item)
  out.has_item = stack ~= nil
  if stack then out.transferred = cs.transfer_stack(stack) end
  out.can_build_from_cursor = p.can_build_from_cursor{position = pos, direction = dir}
  local existing = {}
  for _, e in pairs(c.surface.find_entities_filtered{name = name, position = pos, radius = 2}) do
    existing[e.unit_number or 0] = true
  end
  capture = {}
  local ok, err = pcall(p.build_from_cursor, {position = pos, direction = dir})
  out.events = capture
  capture = nil
  out.build_call_ok = ok
  if not ok then out.build_error = tostring(err) end
  for _, e in pairs(c.surface.find_entities_filtered{name = name, position = pos, radius = 2}) do
    if not existing[e.unit_number or 0] then
      out.created = {name = e.name, position = pos_of(e.position),
                     direction = DIR_NAMES[e.direction] or e.direction, unit_number = e.unit_number,
                     last_user = e.last_user and e.last_user.name or nil}
      if e.type == "mining-drill" then
        for k, v in pairs(defines.entity_status) do if v == e.status then out.created.status = k end end
      end
    end
  end
  out.undo_items_delta = undo and (undo.get_undo_item_count() - undo_before) or nil
  p.clear_cursor()
  if prior then
    local s2 = inv.find_item_stack(prior.name)
    if s2 then cs.transfer_stack(s2) end
  end
  local now = cs.valid_for_read and {name = cs.name, count = cs.count} or nil
  out.cursor_restored = (prior == nil and now == nil) or
    (prior ~= nil and now ~= nil and prior.name == now.name and prior.count == now.count)
  local after = inv_counts(c)
  if now then after[now.name] = (after[now.name] or 0) + now.count end
  local delta = {}
  for k, v in pairs(after) do if v ~= (before[k] or 0) then delta[k] = v - (before[k] or 0) end end
  for k, v in pairs(before) do if after[k] == nil then delta[k] = -v end end
  out.inventory_delta = delta
  return out
end

-- {items = {name = count}, player?}: set up the connected player's inventory (test tooling).
handlers.dev_give_player = function(args)
  local p = target_player(args)
  if not (p and p.valid and p.character) then return {ok = false, error = "no_player"} end
  for name, count in pairs(args.items or {}) do
    if count > 0 then p.insert{name = name, count = count} else p.remove_item{name = name, count = -count} end
  end
  return {inventory = inv_counts(p.character), position = pos_of(p.character.position)}
end

-- {x, y, radius?=0.5}: what is at a spot (entities incl. items on ground), and the tile there.
-- Electric poles also list `copper`: the positions of the poles their copper wire reaches.
-- Entities holding fluid list `fluid` (name -> amount) and `segment` (their fluid segment id).
handlers.dev_at = function(args)
  local s = game.surfaces["nauvis"]
  local p = {x = args.x, y = args.y}
  local out = {tile = s.get_tile(p.x, p.y).name, entities = {}}
  for _, e in pairs(s.find_entities_filtered{position = p, radius = tonumber(args.radius) or 0.5}) do
    local copper = nil
    if e.type == "electric-pole" then
      copper = {}
      local con = e.get_wire_connector(defines.wire_connector_id.pole_copper, false)
      for _, c in pairs(con and con.connections or {}) do
        copper[#copper + 1] = pos_of(c.target.owner.position)
      end
    end
    local fluid, segment = nil, nil
    if e.fluids_count and e.fluids_count > 0 then
      fluid = e.get_fluid_contents()
      local ok, id = pcall(function() return e.get_fluid_segment_id(1) end)
      segment = ok and id or nil
    end
    out.entities[#out.entities + 1] = {name = e.name, type = e.type, position = pos_of(e.position),
                                       fluid = fluid, segment = segment,
                                       direction = DIR_NAMES[e.direction] or e.direction,
                                       unit_number = e.unit_number,
                                       stack = e.type == "item-entity" and e.stack.name or nil,
                                       copper = copper,
                                       drop_position = e.type == "mining-drill" and
                                                       pos_of(e.drop_position) or nil}
  end
  return out
end

-- {unit_number, items = {name = count}, inventory? = "fuel" | "input" | "output" | "chest"}: put
-- items straight into a building (test set-up only; the real mod's insert is Task 5). Without
-- `inventory`, entity.insert decides (fuel into fuel, ore into input). Reports the contents.
handlers.dev_insert = function(args)
  local e = by_unit(tonumber(args.unit_number) or 0)
  if not (e and e.valid) then return {ok = false, error = "bad_args", detail = "unit_number"} end
  local which = {fuel = defines.inventory.fuel, input = defines.inventory.crafter_input,
                 output = defines.inventory.crafter_output, chest = defines.inventory.chest}
  local inserted = {}
  for name, count in pairs(args.items or {}) do
    local target = e
    if args.inventory then target = e.get_inventory(which[args.inventory]) end
    inserted[name] = target.insert{name = name, count = count}
  end
  local contents = {}
  for i = 1, e.get_max_inventory_index() do
    local inv = e.get_inventory(i)
    if inv then
      for _, it in pairs(inv.get_contents()) do contents[it.name] = (contents[it.name] or 0) + it.count end
    end
  end
  return {inserted = inserted, contents = contents}
end

-- {name, x, y}: an item on the ground (one item-on-ground entity).
handlers.dev_spill = function(args)
  local s = game.surfaces["nauvis"]
  local e = s.create_entity{name = "item-on-ground", position = {x = args.x, y = args.y},
                            stack = {name = args.name, count = 1}}
  return {placed = e ~= nil, position = e and pos_of(e.position) or nil}
end

-- {radius? = 400, x? = 0, y? = 0}: what is around a point (spawn by default), for picking a seed.
-- Generates the chunks first. Resources: name -> {entities, amount, nearest}; trees / rocks / enemy
-- spawners / worms: count and nearest; water: nearest water tile.
handlers.dev_survey = function(args)
  local s = game.surfaces["nauvis"]
  local r = math.min(tonumber(args.radius) or 400, 1024)
  local p = {x = tonumber(args.x) or 0, y = tonumber(args.y) or 0}
  s.request_to_generate_chunks(p, math.ceil(r / 32) + 1)
  s.force_generate_chunk_requests()
  local area = {{p.x - r, p.y - r}, {p.x + r, p.y + r}}
  local function d(e)
    local q = e.position or e
    return math.sqrt((q.x - p.x) ^ 2 + (q.y - p.y) ^ 2)
  end
  local function nearest_of(list)
    local best, bp
    for _, e in pairs(list) do
      local dd = d(e)
      if dd <= r and (best == nil or dd < best) then best, bp = dd, e.position end
    end
    return best and round(best) or nil, bp and pos_of(bp) or nil
  end
  local out = {radius = r, centre = p, resources = {}, seed = s.map_gen_settings.seed}
  local res = s.find_entities_filtered{area = area, type = "resource"}
  for _, e in pairs(res) do
    local dd = d(e)
    if dd <= r then
      local t = out.resources[e.name]
      if not t then t = {entities = 0, amount = 0, within_60 = 0} out.resources[e.name] = t end
      t.entities = t.entities + 1
      t.amount = t.amount + e.amount
      if dd <= 60 then t.within_60 = t.within_60 + 1 end
      if t.nearest == nil or dd < t.nearest then t.nearest = round(dd) t.nearest_at = pos_of(e.position) end
    end
  end
  local function summary(filter)
    filter.area = area
    local list = s.find_entities_filtered(filter)
    local n, n60 = 0, 0
    for _, e in pairs(list) do
      local dd = d(e)
      if dd <= r then n = n + 1 end
      if dd <= 60 then n60 = n60 + 1 end
    end
    local nd, np = nearest_of(list)
    return {count = n, within_60 = n60, nearest = nd, nearest_at = np}
  end
  out.trees = summary{type = "tree"}
  out.rocks = summary{type = "simple-entity"}
  out.spawners = summary{type = "unit-spawner"}
  out.worms = summary{type = "turret", force = "enemy"}
  local wt = s.find_tiles_filtered{area = area, collision_mask = "water_tile"}
  local best, bp
  for _, t in pairs(wt) do
    local q = {x = t.position.x + 0.5, y = t.position.y + 0.5}
    local dd = d(q)
    if best == nil or dd < best then best, bp = dd, q end
  end
  out.water = {tiles = #wt, nearest = best and round(best) or nil, nearest_at = bp}
  return out
end

-- {x?, y?, radius? = 24}: what the honesty suite sums before and after a cheat attempt, around the
-- test character (or x, y): `items` = every item in the character's inventories (main, guns,
-- ammo, armor, trash), in its crafting queue's reserved ingredients (as the queue's own count of
-- crafts, `crafting`), in every inventory of every other entity in the area, and on the ground
-- (item-entity stacks); `entities` = entity counts by name (not the character, not items on the
-- ground); `resources` = resource amounts by name; tick and paused. Reads only.
handlers.dev_totals = function(args)
  local c = test_character()
  local s = game.surfaces["nauvis"]
  local p = {x = tonumber(args.x) or (c and c.position.x) or 0,
             y = tonumber(args.y) or (c and c.position.y) or 0}
  local items, entities, resources = {}, {}, {}
  local function add_inv(inv)
    if not inv then return end
    for _, it in pairs(inv.get_contents()) do items[it.name] = (items[it.name] or 0) + it.count end
  end
  local function add_entity_invs(e)
    local ok, max = pcall(function() return e.get_max_inventory_index() end)
    for i = 1, (ok and max or 0) do add_inv(e.get_inventory(i)) end
  end
  if c then add_entity_invs(c) end
  local crafting = 0
  for _, q in pairs(c and c.crafting_queue or {}) do crafting = crafting + q.count end
  for _, e in pairs(s.find_entities_filtered{position = p, radius = tonumber(args.radius) or 24}) do
    if e.type == "item-entity" then
      items[e.stack.name] = (items[e.stack.name] or 0) + e.stack.count
    elseif e.type == "resource" then
      resources[e.name] = (resources[e.name] or 0) + e.amount
    elseif e ~= c then
      entities[e.name] = (entities[e.name] or 0) + 1
      add_entity_invs(e)
    end
  end
  return {tick = game.tick, paused = game.tick_paused, items = items, entities = entities,
          resources = resources, crafting = crafting}
end

-- {start = true} clears and starts recording the test character's position on every tick (at
-- most 36000 samples); {} returns the samples [{tick, x, y}] so far and stops recording; also the
-- character's running speed (tiles per tick: character_running_speed).
handlers.dev_track = function(args)
  local c = need_test_character()
  if args.start then
    storage.dev_track = {{tick = game.tick, x = c.position.x, y = c.position.y}}
    storage.dev_tracking = true
    return {tick = game.tick}
  end
  storage.dev_tracking = false
  return {samples = storage.dev_track or {}, running_speed = c.character_running_speed}
end

-- The commands registered by every mod: {name = help}, so a test can see which exist and what
-- they say (game.commands / commands.commands).
handlers.dev_commands = function(args)
  return {commands = commands.commands, game_commands = commands.game_commands}
end

-- The Autopilot window: `lines` {goal, now, thinking} ({caption, tooltip} each; absent: hidden;
-- null when no run is live), `model`, the whole window as a player with the default view sees it
-- (status chip, action button, goal, now, progress row, objective, last; the server has no
-- player to read GUI elements from: gui.model), and `players`, what each player's window's
-- elements show (gui.captions). Reads only.
handlers.dev_panel = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  return remote.call(AUTOPILOT, "panel_lines")
end

-- As if a player typed `text` into the window's "Add for the player" box and pressed "Add rule" /
-- "Add lesson" (`kind` = "rule" | "lesson"; `player` = the player index, default 1: the server has
-- none, so the note carries the player's name only when there is one). The only way to make a
-- note without the window.
handlers.dev_player_note = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  return remote.call(AUTOPILOT, "player_note", args.player or 1, args.kind, args.text)
end

-- As if the run's player pressed the GUI's Take back button (works in `requested` too).
handlers.dev_take_back_button = function(args)
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  local res = remote.call(AUTOPILOT, "take_back_button")
  return {taken_back = res.ok}
end

------------------------------------------------------------------------------ in-world measurements
-- Test tooling only (green-science plan, Task 1): what prototypes don't tell, measured in the
-- world. Each dev_measure_* builds a rig by script in its own cleared 32x32 slot (landfill, far
-- from spawn's tests) on its own force, autopilot-measure, so the player force's research,
-- production statistics and electric networks are untouched. Set-up items, script power
-- (electric-energy-interface), script water (infinity-pipe), infinity chests and loaders feeding
-- and draining belts are allowed here: this is measurement, never a run. dev_measure_read reports each rig's cumulative counters and the
-- tick; a test reads twice, game time passing in between (dev_run_ticks), and divides.
-- dev_measure_clear removes every rig and resets the force.

local MEASURE_FORCE = "autopilot-measure"
local RIG_BASE = {x = -256, y = -256}
local RIG_SLOT = 32
local RIG_COLS = 6

local function measure_force()
  return game.forces[MEASURE_FORCE] or game.create_force(MEASURE_FORCE)
end

local function rig_list()
  storage.dev_rigs = storage.dev_rigs or {}
  return storage.dev_rigs
end

-- A new rig in the next free slot, cleared and landfilled.
local function new_rig(kind, params)
  local k = storage.dev_rig_next or 0
  storage.dev_rig_next = k + 1
  local ox = RIG_BASE.x + (k % RIG_COLS) * RIG_SLOT
  local oy = RIG_BASE.y + math.floor(k / RIG_COLS) * RIG_SLOT
  local s = game.surfaces["nauvis"]
  s.request_to_generate_chunks({ox + RIG_SLOT / 2, oy + RIG_SLOT / 2}, 1)
  s.force_generate_chunk_requests()
  local area = {{ox, oy}, {ox + RIG_SLOT, oy + RIG_SLOT}}
  for _, e in pairs(s.find_entities_filtered{area = area}) do
    if e.valid and e.type ~= "character" then e.destroy() end
  end
  local tiles = {}
  for x = ox, ox + RIG_SLOT - 1 do
    for y = oy, oy + RIG_SLOT - 1 do tiles[#tiles + 1] = {name = "landfill", position = {x, y}} end
  end
  s.set_tiles(tiles)
  local rig = {id = k + 1, kind = kind, params = params, ox = ox, oy = oy, area = area,
               clear_outputs = {}}
  rig_list()[rig.id] = rig
  return rig
end

-- An entity at rig-relative (x, y); errors when the game refuses.
local function make(rig, name, x, y, opts)
  opts = opts or {}
  local e = game.surfaces["nauvis"].create_entity{
    name = name, position = {rig.ox + x, rig.oy + y}, force = measure_force(),
    direction = opts.direction or defines.direction.north, type = opts.type,
    create_build_effect_smoke = false}
  if not e then error("could not create " .. name .. " at " .. x .. "," .. y) end
  if e.type == "electric-pole" then
    -- a pole wires itself to poles in reach, a neighbouring rig's too: keep each rig's network
    -- its own (the power rig measured 1.61 MW instead of 1.55 while wired to its neighbour)
    local con = e.get_wire_connector(defines.wire_connector_id.pole_copper, false)
    for _, c in pairs(con and con.connections or {}) do
      local p = c.target.owner.position
      if p.x < rig.ox or p.x > rig.ox + RIG_SLOT or p.y < rig.oy or p.y > rig.oy + RIG_SLOT then
        con.disconnect_from(c.target)
      end
    end
  end
  return e
end

-- Script power for electric rigs: a substation (supply 9: an 18x18 square) at (x, y) and an
-- electric-energy-interface next to it.
local function power(rig, x, y)
  make(rig, "substation", x, y)
  local eei = make(rig, "electric-energy-interface", x, y + 3)
  eei.electric_buffer_size = 1e10
  eei.power_production = 1e8
end

-- A drain: everything that reaches it is deleted (an infinity chest removing unfiltered items).
local function drain(rig, x, y)
  local c = make(rig, "infinity-chest", x, y)
  c.remove_unfiltered_items = true
  return c
end

local function tile_centre(p, rig)
  return {x = math.floor(p.x) + 0.5 - rig.ox, y = math.floor(p.y) + 0.5 - rig.oy}
end

-- An infinity chest at (x, y) that always holds `item`.
local function source(rig, x, y, item)
  local c = make(rig, "infinity-chest", x, y)
  c.set_infinity_container_filter(1, {name = item, count = 100, mode = "exactly"})
  return c
end

-- A belt along +x on row y from x1 to x2 (rig-relative tile centres), fully fed: `items` =
-- {north lane item?, south lane item?}, each lane filled by side-loading at x1 + 1 from a short
-- belt that a loader fills from an infinity chest (a loader-fed belt carries 15 items/s,
-- measured; insert_at_back every tick only ~12). `into`: nil (the belt backs up), "drain", or
-- "chest" (a loader at x2 + 1 into a counted chest at x2 + 2).
local function fed_belt(rig, belt, y, x1, x2, items, into)
  for x = x1, x2 do make(rig, belt, x, y, {direction = defines.direction.east}) end
  local fx = x1 + 1
  if items[1] then
    source(rig, fx, y - 3, items[1])
    make(rig, "loader-1x1", fx, y - 2, {direction = defines.direction.south, type = "output"})
    make(rig, belt, fx, y - 1, {direction = defines.direction.south})
  end
  if items[2] then
    source(rig, fx, y + 3, items[2])
    make(rig, "loader-1x1", fx, y + 2, {direction = defines.direction.north, type = "output"})
    make(rig, belt, fx, y + 1, {direction = defines.direction.north})
  end
  local chest = nil
  if into then
    make(rig, "loader-1x1", x2 + 1, y, {direction = defines.direction.east, type = "input"})
    if into == "drain" then drain(rig, x2 + 2, y) else chest = make(rig, "iron-chest", x2 + 2, y) end
  end
  return chest
end

local MEASURE_ITEM = "iron-plate"

-- {inserter, from = "chest" | "belt" | "belt_backed_up", to = "chest" | "assembler"}: one
-- inserter (picking north, dropping south) moving iron plates chest -> chest, belt -> chest (a
-- fully fed yellow belt moving past it to a drain, or backed up: nothing drains it), or chest ->
-- an assembling machine 2 on transport-belt (two ingredients: plate + gear; its output is cleared
-- every tick so it never stops). Counted: items in the target chest, or taken from the source
-- chest (to = assembler).
handlers.dev_measure_inserter = function(args)
  local name = args.inserter or "inserter"
  local proto = prototypes.entity[name]
  if not proto or proto.type ~= "inserter" then
    return {ok = false, error = "bad_args", detail = "inserter must be an inserter name"}
  end
  local from, to = args.from or "chest", args.to or "chest"
  if not ({chest = true, belt = true, belt_backed_up = true})[from] or
     not ({chest = true, assembler = true})[to] or (to == "assembler" and from ~= "chest") then
    return {ok = false, error = "bad_args",
            detail = "from chest|belt|belt_backed_up, to chest|assembler (assembler: from chest)"}
  end
  local rig = new_rig("inserter", {inserter = name, from = from, to = to})
  power(rig, 3, 14)
  local ins = make(rig, name, 8.5, 8.5, {direction = defines.direction.north})
  if ins.burner then ins.get_fuel_inventory().insert{name = "coal", count = 20} end
  local pick, drop = tile_centre(ins.pickup_position, rig), tile_centre(ins.drop_position, rig)
  local src = nil
  if from == "chest" then
    src = make(rig, "iron-chest", pick.x, pick.y)
    if to == "assembler" then
      src.insert{name = "iron-plate", count = 1500}
      src.insert{name = "iron-gear-wheel", count = 1500}
    else
      src.insert{name = MEASURE_ITEM, count = 3000}
    end
  else
    fed_belt(rig, "transport-belt", pick.y, pick.x - 5, pick.x + 5,
             {MEASURE_ITEM, MEASURE_ITEM}, from == "belt" and "drain" or nil)
  end
  if to == "chest" then
    rig.target = make(rig, "iron-chest", drop.x, drop.y)
  else
    local am = make(rig, "assembling-machine-2", drop.x, drop.y + 1)
    am.set_recipe("transport-belt")
    rig.clear_outputs[#rig.clear_outputs + 1] = am
    rig.source = src
    rig.source_start = src.get_item_count()
  end
  rig.inserter = ins
  return {id = rig.id, pickup = pick, drop = drop}
end

-- {belt? = "transport-belt", lanes? = 2}: a belt 20 tiles long fully fed on `lanes` lanes (1:
-- one lane only) and drained by a loader into a chest at its end:
-- counted, the items in the chest (a fully compressed belt's throughput).
handlers.dev_measure_belt = function(args)
  local belt = args.belt or "transport-belt"
  local lanes = tonumber(args.lanes) or 2
  local rig = new_rig("belt", {belt = belt, lanes = lanes})
  rig.target = fed_belt(rig, belt, 4.5, 2.5, 21.5,
                        {MEASURE_ITEM, lanes == 2 and MEASURE_ITEM or nil}, "chest")
  return {id = rig.id}
end

-- {into = "chest" | "belt" | "furnace"}: an electric mining drill on a 5x5 field of iron ore
-- (script ore, 1e6 each, so the field never runs out), dropping into a chest, onto a belt that a
-- loader drains into a chest (counted), or into a fuelled stone furnace (counted: plates made +
-- ore waiting in it).
handlers.dev_measure_drill = function(args)
  local into = args.into or "chest"
  if not ({chest = true, belt = true, furnace = true})[into] then
    return {ok = false, error = "bad_args", detail = "into chest|belt|furnace"}
  end
  local rig = new_rig("drill", {into = into})
  for x = 6, 10 do
    for y = 6, 10 do make(rig, "iron-ore", x + 0.5, y + 0.5).amount = 1000000 end
  end
  power(rig, 3, 14)
  local d = make(rig, "electric-mining-drill", 8.5, 8.5, {direction = defines.direction.north})
  local drop = tile_centre(d.drop_position, rig)
  if into == "chest" then
    rig.target = make(rig, "iron-chest", drop.x, drop.y)
  elseif into == "belt" then
    for x = drop.x, drop.x + 3 do
      make(rig, "transport-belt", x, drop.y, {direction = defines.direction.east})
    end
    make(rig, "loader-1x1", drop.x + 4, drop.y, {direction = defines.direction.east,
                                                 type = "input"})
    rig.target = make(rig, "iron-chest", drop.x + 5, drop.y)
  else
    local f = make(rig, "stone-furnace", drop.x + 0.5, drop.y - 0.5)
    f.get_fuel_inventory().insert{name = "coal", count = 50}
    rig.furnace = f
  end
  rig.drill = d
  return {id = rig.id, drop = drop}
end

-- {inserter? = "inserter"}: a stone furnace fed by one inserter from a backed-up belt carrying
-- iron ore on one lane and coal on the other, emptied by a second inserter into
-- a chest. Counted: plates in the chest, and `crafted` (products_finished + crafting_progress).
handlers.dev_measure_furnace = function(args)
  local name = args.inserter or "inserter"
  local rig = new_rig("furnace", {inserter = name})
  power(rig, 3, 14)
  fed_belt(rig, "transport-belt", 4.5, 2.5, 12.5, {"iron-ore", "coal"}, nil)
  make(rig, name, 8.5, 5.5, {direction = defines.direction.north})
  rig.furnace = make(rig, "stone-furnace", 9, 7)
  make(rig, name, 8.5, 8.5, {direction = defines.direction.north})
  rig.target = make(rig, "iron-chest", 8.5, 9.5)
  return {id = rig.id}
end

-- {assemblers? = 10}: one boiler (water from an infinity pipe; coal topped up by script and
-- counted) and two steam engines powering `assemblers` assembling machines 2 on iron gear wheels
-- (plates topped up, gears cleared every 10 ticks, so they always work). Counted: the engines'
-- energy_generated_last_tick summed every tick, coal put into the boiler, the boiler's fuel and
-- remaining burning fuel, gears made.
handlers.dev_measure_power = function(args)
  local n = math.max(1, math.min(tonumber(args.assemblers) or 10, 10))
  local rig = new_rig("power", {assemblers = n})
  local pipe = make(rig, "infinity-pipe", 0.5, 20.5)
  pipe.set_infinity_pipe_filter{name = "water", percentage = 1, temperature = 15,
                                mode = "at-least"}
  local boiler = make(rig, "boiler", 2.5, 20, {direction = defines.direction.north})
  rig.engines = {make(rig, "steam-engine", 2.5, 16.5, {direction = defines.direction.north}),
                 make(rig, "steam-engine", 2.5, 11.5, {direction = defines.direction.north})}
  make(rig, "substation", 8, 20)
  make(rig, "substation", 22, 20)
  rig.assemblers = {}
  for i = 0, n - 1 do
    local am = make(rig, "assembling-machine-2", 6.5 + (i % 5) * 4, i < 5 and 12.5 or 16.5)
    am.set_recipe("iron-gear-wheel")
    rig.assemblers[#rig.assemblers + 1] = am
  end
  rig.boiler = boiler
  rig.coal_inserted = boiler.get_fuel_inventory().insert{name = "coal", count = 5}
  rig.engine_j = 0
  return {id = rig.id}
end

-- {}: a powered lab with 10 automation science packs researching automation (10 units) for the
-- measuring force (its trigger prerequisites marked researched). Counted: research progress.
handlers.dev_measure_lab = function(args)
  local rig = new_rig("lab", {})
  local f = measure_force()
  for _, t in ipairs({"steam-power", "electronics", "automation-science-pack"}) do
    f.technologies[t].researched = true
  end
  f.research_queue = {"automation"}
  power(rig, 3, 14)
  rig.lab = make(rig, "lab", 8.5, 8.5)
  rig.lab.insert{name = "automation-science-pack", count = 10}
  return {id = rig.id, current = f.current_research and f.current_research.name or nil}
end

-- {name = "underground-belt" | "pipe-to-ground"}: pairs at distance d = 1 .. 14 (entrance to
-- exit, in tiles), one row each; which pairs the game connects. Immediate (no ticks).
handlers.dev_measure_underground = function(args)
  local name = args.name or "underground-belt"
  if name ~= "underground-belt" and name ~= "pipe-to-ground" then
    return {ok = false, error = "bad_args", detail = "name underground-belt|pipe-to-ground"}
  end
  local rig = new_rig("underground", {name = name})
  local connected, max_d = {}, 0
  for d = 1, 14 do
    local y = 1.5 + d * 2
    local ok
    if name == "underground-belt" then
      local a = make(rig, name, 2.5, y, {direction = defines.direction.east, type = "input"})
      local b = make(rig, name, 2.5 + d, y, {direction = defines.direction.east, type = "output"})
      ok = a.underground_belt_neighbour == b
    else
      local a = make(rig, name, 2.5, y, {direction = defines.direction.west})
      local b = make(rig, name, 2.5 + d, y, {direction = defines.direction.east})
      ok = a.get_fluid_segment_id(1) == b.get_fluid_segment_id(1)
    end
    connected[#connected + 1] = {distance = d, connected = ok}
    if ok and d == max_d + 1 then max_d = d end
  end
  return {id = rig.id, name = name, pairs = connected, max_distance = max_d,
          gap_tiles = max_d - 1}
end

-- {}: how underground belts' ends work, for build_plan and the planning tools (Task 9). Each case
-- is one row of a rig, built with create_entity (the fallback's call); immediate (no ticks).
-- Reports per case each belt's belt_to_ground_type, direction and the x (relative to the row's
-- first tile) of its underground neighbour (none when unpaired).
handlers.dev_measure_underground_ends = function(args)
  local rig = new_rig("underground_ends", {})
  local E, W = defines.direction.east, defines.direction.west
  local row = 0
  local out = {id = rig.id}
  local function case(key, specs, then_fn)
    row = row + 1
    local y = 1.5 + row * 2
    local made = {}
    for _, sp in ipairs(specs) do
      made[#made + 1] = make(rig, sp[4] or "underground-belt", 2.5 + sp[1], y,
                             {direction = sp[2], type = sp[3]})
    end
    if then_fn then then_fn(made) end
    local res = {}
    for i, e in ipairs(made) do
      local n = e.underground_belt_neighbour
      res[i] = {x = e.position.x - rig.ox - 2.5, type = e.belt_to_ground_type,
                direction = DIR_NAMES[e.direction] or e.direction,
                neighbour = n and (n.position.x - rig.ox - 2.5) or "none"}
    end
    out[key] = res
  end
  -- an input and an output both facing east (the way items travel), 3 apart
  case("typed_east", {{0, E, "input"}, {3, E, "output"}})
  -- the output built first
  case("output_first", {{3, E, "output"}, {0, E, "input"}})
  -- no type: what create_entity makes of the second
  case("untyped", {{0, E}, {3, E}})
  -- rotate() on a lone input
  case("rotated", {{0, E, "input"}}, function(m) out.rotate_returned = m[1].rotate() end)
  -- something of the same name between an input and its output
  case("input_between", {{0, E, "input"}, {2, E, "input"}, {4, E, "output"}})
  case("output_back_between", {{0, E, "input"}, {2, W, "output"}, {4, E, "output"}})
  case("other_tier_between", {{0, E, "input"}, {2, E, "input", "fast-underground-belt"},
                              {4, E, "output"}})
  return out
end

local function item_count(e)
  return e and e.valid and e.get_item_count() or 0
end

-- {}: every rig's cumulative counters and the tick.
handlers.dev_measure_read = function(args)
  local out = {}
  for id, rig in pairs(rig_list()) do
    local r = {id = id, kind = rig.kind, params = rig.params}
    if rig.target then r.count = item_count(rig.target) end
    if rig.source then r.count = rig.source_start - item_count(rig.source) end
    if rig.kind == "drill" and rig.furnace then
      local f = rig.furnace
      r.plates = f.get_inventory(defines.inventory.crafter_output).get_item_count("iron-plate")
      r.ore = f.get_inventory(defines.inventory.crafter_input).get_item_count("iron-ore")
      r.count = r.plates + r.ore
    end
    if rig.kind == "furnace" then
      -- plates in the chest come in whole numbers; finished + progress is the exact count
      r.crafted = rig.furnace.products_finished + rig.furnace.crafting_progress
      r.status = rig.furnace.status
    end
    if rig.kind == "power" then
      local b = rig.boiler
      r.engine_j = rig.engine_j
      r.coal_inserted = rig.coal_inserted
      r.coal_in_fuel = b.get_fuel_inventory().get_item_count("coal")
      r.burner_remaining_j = b.burner.remaining_burning_fuel
      local made = 0
      for _, am in ipairs(rig.assemblers) do made = made + am.products_finished end
      r.gears = made
      r.engines_last_tick_j = {}
      for _, e in ipairs(rig.engines) do
        r.engines_last_tick_j[#r.engines_last_tick_j + 1] = e.energy_generated_last_tick
      end
    end
    if rig.kind == "lab" then
      local f = measure_force()
      local t = f.technologies["automation"]
      r.technology = f.current_research and f.current_research.name or nil
      r.progress = f.research_progress
      r.researched = t.researched
      r.unit_count = t.research_unit_count
      r.unit_seconds = t.research_unit_energy / 60
    end
    out[#out + 1] = r
  end
  table.sort(out, function(a, b) return a.id < b.id end)
  return {tick = game.tick, rigs = out}
end

-- {}: removes every rig and resets the measuring force (its research).
handlers.dev_measure_clear = function(args)
  local s = game.surfaces["nauvis"]
  local n = 0
  for _, rig in pairs(rig_list()) do
    for _, e in pairs(s.find_entities_filtered{area = rig.area}) do
      if e.valid and e.type ~= "character" then
        e.destroy()
        n = n + 1
      end
    end
  end
  storage.dev_rigs, storage.dev_rig_next = {}, 0
  if game.forces[MEASURE_FORCE] then game.forces[MEASURE_FORCE].reset() end
  return {removed = n}
end

------------------------------------------------------------------------------ observation scenes
-- Test set-up for the observation-at-scale tests (green-science plan, Task 3): small factories
-- built by script on the PLAYER force (the run's force, so the run's observations see them), each
-- in its own landfilled 48x48 slot east of spawn. Set-up items are allowed here: tests, not a run.

local SCENE_BASE = {x = 192, y = -96}
local SCENE_SLOT = 48

local function new_scene(kind)
  local k = storage.dev_scene_next or 0
  storage.dev_scene_next = k + 1
  local ox, oy = SCENE_BASE.x + (k % 6) * SCENE_SLOT, SCENE_BASE.y + math.floor(k / 6) * SCENE_SLOT
  local s = game.surfaces["nauvis"]
  s.request_to_generate_chunks({ox + SCENE_SLOT / 2, oy + SCENE_SLOT / 2}, 2)
  s.force_generate_chunk_requests()
  local area = {{ox, oy}, {ox + SCENE_SLOT, oy + SCENE_SLOT}}
  for _, e in pairs(s.find_entities_filtered{area = area}) do
    if e.valid and e.type ~= "character" then e.destroy() end
  end
  local tiles = {}
  for x = ox, ox + SCENE_SLOT - 1 do
    for y = oy, oy + SCENE_SLOT - 1 do tiles[#tiles + 1] = {name = "landfill", position = {x, y}} end
  end
  s.set_tiles(tiles)
  -- a player's factory stands where the player has been: its slot and a chunk around it charted
  chart_box(s, ox - 32, oy - 32, ox + SCENE_SLOT + 32, oy + SCENE_SLOT + 32)
  storage.dev_scenes = storage.dev_scenes or {}
  local scene = {kind = kind, ox = ox, oy = oy, area = area}
  storage.dev_scenes[#storage.dev_scenes + 1] = scene
  return scene
end

local function put(scene, name, x, y, opts)
  opts = opts or {}
  local e = game.surfaces["nauvis"].create_entity{
    name = name, position = {scene.ox + x, scene.oy + y}, force = "player",
    direction = opts.direction or defines.direction.north, type = opts.type,
    create_build_effect_smoke = false}
  if not e then error("could not create " .. name .. " at " .. x .. "," .. y) end
  return e
end

local function brief_of(e)
  return {unit_number = e.unit_number, name = e.name, position = pos_of(e.position)}
end

-- {kind}: one of
--   no_gears:   a powered assembling machine 1 on burner-inserter (or `recipe`) with 10 iron
--               plates and no gears (script power: an electric-energy-interface and a substation);
--   full_chest: a yellow belt 8 tiles east, fed iron plates by a loader from an infinity chest,
--               ending in a burner inserter (fuelled) into a wooden chest that is already full;
--   power:      water from an infinity pipe, a boiler with `coal` (default 1) coal, one steam
--               engine, a small pole and 3 assembling machines 1 on iron-gear-wheel with 200
--               plates each;
--   furnace:    a stone furnace with 20 coal and 50 iron ore, smelting;
--   starved_line: a stone furnace smelting iron plates (infinity chest of ore, inserter) onto a
--               belt along three gear assemblers (assembling machine 1, an inserter in and one out into a chest each): the
--               plates are far fewer than the assemblers take;
--   contamination_line: iron plates (infinity chest, loader) on a belt east along row 10 past two gear
--               assemblers (an inserter in each); with `coal` true a coal belt (infinity chest, loader)
--               runs north up column 8 and side-loads onto it at x 8.5 (out.entry = the coal
--               belt next to it, out.join = the iron belt it joins);
--   belt_dense: a belt full of iron plates (infinity chest, loader, blocked end) and a powered
--               gear assembler with none;
--   route_belt: a belt fed iron plates, an empty trunk belt across the slot and a burner
--               inserter into a chest: the ends of a belt route to build (start, goal).
-- Returns the slot's area and the entities that matter, by role.
handlers.dev_scene = function(args)
  local kind = args.kind
  local E, N = defines.direction.east, defines.direction.north
  local scene, out = nil, {}
  if kind == "no_gears" then
    scene = new_scene(kind)
    put(scene, "substation", 4, 4)
    local eei = put(scene, "electric-energy-interface", 4, 7)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local am = put(scene, "assembling-machine-1", 8.5, 4.5)
    am.set_recipe(args.recipe or "burner-inserter")
    am.insert{name = "iron-plate", count = 10}
    out.assembler = brief_of(am)
  elseif kind == "full_chest" then
    scene = new_scene(kind)
    local src = put(scene, "infinity-chest", 2.5, 4.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 3.5, 4.5, {direction = E, type = "output"})
    local belts = {}
    for x = 4, 11 do belts[#belts + 1] = put(scene, "transport-belt", x + 0.5, 4.5, {direction = E}) end
    local ins = put(scene, "burner-inserter", 12.5, 4.5, {direction = defines.direction.west})
    ins.get_fuel_inventory().insert{name = "coal", count = 5}
    local chest = put(scene, "wooden-chest", 13.5, 4.5)
    chest.insert{name = "iron-plate", count = 1600}
    out.first_belt, out.last_belt = brief_of(belts[1]), brief_of(belts[#belts])
    out.chest = brief_of(chest)
    out.chest_free = chest.get_inventory(defines.inventory.chest).count_empty_stacks()
  elseif kind == "power" then
    scene = new_scene(kind)
    local pipe = put(scene, "infinity-pipe", 0.5, 20.5)
    pipe.set_infinity_pipe_filter{name = "water", percentage = 1, temperature = 15,
                                  mode = "at-least"}
    local boiler = put(scene, "boiler", 2.5, 20, {direction = N})
    local engine = put(scene, "steam-engine", 2.5, 16.5, {direction = N})
    boiler.get_fuel_inventory().insert{name = "coal", count = tonumber(args.coal) or 1}
    local pole = put(scene, "small-electric-pole", 5.5, 16.5)
    local ams = {}
    for i = 0, 2 do
      local am = put(scene, "assembling-machine-1", 8.5 + i * 3, 16.5)
      am.set_recipe("iron-gear-wheel")
      am.insert{name = "iron-plate", count = 200}
      ams[#ams + 1] = brief_of(am)
    end
    put(scene, "small-electric-pole", 11.5, 18.5)
    out.pole, out.boiler, out.engine, out.assemblers =
      brief_of(pole), brief_of(boiler), brief_of(engine), ams
    out.network = pole.electric_network_id
  elseif kind == "route_belt" then
    -- iron plates from a loader onto a belt running east that ends at x 5 (the route starts on
    -- x 6, row 24); a trunk belt running south through the whole slot at x 20 (empty); a
    -- burner inserter (fuelled) at x 34 taking from x 33 into a wooden chest at x 35: the
    -- route ends on x 33, row 24, facing east
    scene = new_scene(kind)
    local src = put(scene, "infinity-chest", 1.5, 24.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 2.5, 24.5, {direction = E, type = "output"})
    for x = 3, 5 do put(scene, "transport-belt", x + 0.5, 24.5, {direction = E}) end
    for y = 0, SCENE_SLOT - 1 do
      put(scene, "transport-belt", 20.5, y + 0.5, {direction = defines.direction.south})
    end
    local ins = put(scene, "burner-inserter", 34.5, 24.5, {direction = defines.direction.west})
    ins.get_fuel_inventory().insert{name = "coal", count = 5}
    local chest = put(scene, "wooden-chest", 35.5, 24.5)
    out.start = {x = scene.ox + 6.5, y = scene.oy + 24.5, direction = "east"}
    out.goal = {x = scene.ox + 33.5, y = scene.oy + 24.5, direction = "east"}
    out.trunk_x = scene.ox + 20.5
    out.chest = brief_of(chest)
  elseif kind == "furnace" then
    scene = new_scene(kind)
    local f = put(scene, "stone-furnace", 4, 4)
    f.insert{name = "coal", count = 20}
    f.insert{name = "iron-ore", count = 50}
    out.furnace = brief_of(f)
  elseif kind == "starved_line" then
    scene = new_scene(kind)
    local W, S = defines.direction.west, defines.direction.south
    put(scene, "substation", 4, 5)
    put(scene, "substation", 14, 5)
    local eei = put(scene, "electric-energy-interface", 4, 2)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local src = put(scene, "infinity-chest", 0.5, 10.5)
    src.set_infinity_container_filter(1, {name = "iron-ore", count = 100, mode = "exactly"})
    put(scene, "inserter", 1.5, 10.5, {direction = W})
    local f = put(scene, "stone-furnace", 3, 10)
    f.insert{name = "coal", count = 20}
    put(scene, "inserter", 4.5, 10.5, {direction = W})
    for x = 5, 17 do put(scene, "transport-belt", x + 0.5, 10.5, {direction = E}) end
    out.assemblers, out.inserters = {}, {}
    for _, x in ipairs({7.5, 11.5, 15.5}) do
      local am = put(scene, "assembling-machine-1", x, 7.5)
      am.set_recipe("iron-gear-wheel")
      out.assemblers[#out.assemblers + 1] = brief_of(am)
      out.inserters[#out.inserters + 1] = brief_of(put(scene, "inserter", x, 9.5, {direction = S}))
      put(scene, "inserter", x, 5.5, {direction = S})     -- gears out into a chest
      put(scene, "wooden-chest", x, 4.5)
    end
    out.furnace = brief_of(f)
  elseif kind == "contamination_line" then
    scene = new_scene(kind)
    local S, W = defines.direction.south, defines.direction.west
    put(scene, "substation", 4, 5)
    put(scene, "substation", 14, 5)
    local eei = put(scene, "electric-energy-interface", 4, 2)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local src = put(scene, "infinity-chest", 1.5, 10.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 2.5, 10.5, {direction = E, type = "output"})
    local belts = {}
    for x = 3, 17 do belts[x] = put(scene, "transport-belt", x + 0.5, 10.5, {direction = E}) end
    for _, x in ipairs({12.5, 15.5}) do
      local am = put(scene, "assembling-machine-1", x, 7.5)
      am.set_recipe("iron-gear-wheel")
      put(scene, "inserter", x, 9.5, {direction = S})
      put(scene, "inserter", x, 5.5, {direction = S})
      put(scene, "wooden-chest", x, 4.5)
    end
    if args.coal then
      local coal = put(scene, "infinity-chest", 8.5, 19.5)
      coal.set_infinity_container_filter(1, {name = "coal", count = 100, mode = "exactly"})
      put(scene, "loader-1x1", 8.5, 18.5, {direction = N, type = "output"})
      local first = nil
      for y = 11, 17 do
        local b = put(scene, "transport-belt", 8.5, y + 0.5, {direction = N})
        first = first or b
      end
      out.entry, out.join = brief_of(first), brief_of(belts[8])
    end
  elseif kind == "furnace_feed" then
    -- a belt east along row 10 (x 3 to 17); iron ore side-loaded onto it from the north at x 5.5
    -- (infinity chest, loader, belts: the left lane) and coal from the south at x 5.5 (the right
    -- lane); two stone furnaces beside the belt (an inserter each): ore and coal on separate
    -- lanes, both wanted.
    scene = new_scene(kind)
    local S = defines.direction.south
    put(scene, "substation", 4, 5)
    put(scene, "substation", 14, 5)
    local eei = put(scene, "electric-energy-interface", 4, 2)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local src = put(scene, "infinity-chest", 5.5, 2.5)
    src.set_infinity_container_filter(1, {name = "iron-ore", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 5.5, 3.5, {direction = defines.direction.south, type = "output"})
    for y = 4, 9 do put(scene, "transport-belt", 5.5, y + 0.5, {direction = defines.direction.south}) end
    local belts = {}
    for x = 3, 17 do belts[x] = put(scene, "transport-belt", x + 0.5, 10.5, {direction = E}) end
    for _, x in ipairs({11, 14}) do
      put(scene, "stone-furnace", x, 8)
      put(scene, "inserter", x - 0.5, 9.5, {direction = S})
      put(scene, "inserter", x - 0.5, 6.5, {direction = S})
      put(scene, "wooden-chest", x - 0.5, 5.5)
    end
    local coal = put(scene, "infinity-chest", 5.5, 19.5)
    coal.set_infinity_container_filter(1, {name = "coal", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 5.5, 18.5, {direction = N, type = "output"})
    local first = nil
    for y = 11, 17 do
      local b = put(scene, "transport-belt", 5.5, y + 0.5, {direction = N})
      first = first or b
    end
    out.entry, out.join, out.last = brief_of(first), brief_of(belts[5]), brief_of(belts[17])
  elseif kind == "belt_lanes" then
    -- a belt east along row 10 (15 belts, x 3 to 17); iron plates side-loaded onto it from the
    -- south at x 4.5 (the right lane), coal from the north at x 5.5 (the left lane); copper
    -- plates dropped on it by an inserter at x 9.5 north of the belt (the far, south, right lane);
    -- an inserter at x 14.5 taking from the belt into a chest.
    scene = new_scene(kind)
    local S = defines.direction.south
    put(scene, "substation", 4, 5)
    put(scene, "substation", 14, 5)
    local eei = put(scene, "electric-energy-interface", 4, 2)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local src = put(scene, "infinity-chest", 4.5, 19.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 4.5, 18.5, {direction = N, type = "output"})
    for y = 12, 17 do put(scene, "transport-belt", 4.5, y + 0.5, {direction = N}) end
    local belts = {}
    for x = 3, 17 do belts[x] = put(scene, "transport-belt", x + 0.5, 10.5, {direction = E}) end
    put(scene, "transport-belt", 4.5, 11.5, {direction = N})
    local cu = put(scene, "infinity-chest", 9.5, 8.5)
    cu.set_infinity_container_filter(1, {name = "copper-plate", count = 100, mode = "exactly"})
    local dropper = put(scene, "inserter", 9.5, 9.5, {direction = N})
    local coal = put(scene, "infinity-chest", 5.5, 0.5)
    coal.set_infinity_container_filter(1, {name = "coal", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 5.5, 1.5, {direction = S, type = "output"})
    local first = nil
    for y = 2, 9 do
      local b = put(scene, "transport-belt", 5.5, y + 0.5, {direction = S})
      first = first or b
    end
    local taker = put(scene, "inserter", 14.5, 9.5, {direction = S})
    put(scene, "wooden-chest", 14.5, 8.5)
    out.first, out.join, out.dropper, out.taker = brief_of(first), brief_of(belts[5]),
      brief_of(dropper), brief_of(taker)
    out.start, out.last = brief_of(belts[3]), brief_of(belts[17])
  elseif kind == "belt_through" then
    -- iron plates from an infinity chest (loader) east along row 4 over 10 belts into a loader
    -- that empties them into an infinity chest that keeps nothing: the belt runs full and at
    -- its full speed; with `radar` true a powered radar stands in the scene too
    scene = new_scene(kind)
    local src = put(scene, "infinity-chest", 2.5, 4.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 3.5, 4.5, {direction = E, type = "output"})
    local belts = {}
    for x = 4, 13 do belts[#belts + 1] = put(scene, "transport-belt", x + 0.5, 4.5, {direction = E}) end
    put(scene, "loader-1x1", 14.5, 4.5, {direction = args.sink_dir == "west" and defines.direction.west or E,
                                          type = "input"})
    local sink = put(scene, "infinity-chest", 15.5, 4.5)
    sink.remove_unfiltered_items = true
    if args.radar then
      put(scene, "substation", 4, 10)
      local eei = put(scene, "electric-energy-interface", 4, 13)
      eei.electric_buffer_size = 1e9
      eei.power_production = 1e7
      out.radar = brief_of(put(scene, "radar", 7.5, 10.5))
    end
    out.first_belt, out.last_belt = brief_of(belts[1]), brief_of(belts[#belts])
  elseif kind == "belt_dense" then
    scene = new_scene(kind)
    put(scene, "substation", 4, 8)
    local eei = put(scene, "electric-energy-interface", 4, 11)
    eei.electric_buffer_size = 1e9
    eei.power_production = 1e7
    local src = put(scene, "infinity-chest", 2.5, 4.5)
    src.set_infinity_container_filter(1, {name = "iron-plate", count = 100, mode = "exactly"})
    put(scene, "loader-1x1", 3.5, 4.5, {direction = E, type = "output"})
    for x = 4, 11 do put(scene, "transport-belt", x + 0.5, 4.5, {direction = E}) end
    local am = put(scene, "assembling-machine-1", 8.5, 10.5)
    am.set_recipe("iron-gear-wheel")
    out.assembler = brief_of(am)
  else
    return {ok = false, error = "bad_args",
            detail = "kind must be no_gears, full_chest, power, route_belt, furnace, starved_line, contamination_line, furnace_feed, belt_lanes, belt_through or belt_dense"}
  end
  out.area = {x1 = scene.ox, y1 = scene.oy, x2 = scene.ox + SCENE_SLOT, y2 = scene.oy + SCENE_SLOT}
  return out
end

-- {unit_number, amount? = 10, force? = "enemy"}: the building takes damage from that force
-- (entity.damage: on_entity_damaged fires with that force), as a biter's bite would.
handlers.dev_damage = function(args)
  local e = by_unit(tonumber(args.unit_number) or 0)
  if not (e and e.valid) then return {ok = false, error = "bad_args", detail = "unit_number"} end
  local dealt = e.damage(tonumber(args.amount) or 10, args.force or "enemy")
  return {dealt = dealt, health = e.health}
end

-- {pollution? = 50}: an inactive biter spawner (enemy force; disabled_by_script so
-- it sends nothing) in a new scene slot, with `pollution` put into its chunk (surface.pollute).
handlers.dev_scene_spawner = function(args)
  local scene = new_scene("spawner")
  local sp = game.surfaces["nauvis"].create_entity{
    name = "biter-spawner", position = {scene.ox + 24, scene.oy + 24}, force = "enemy"}
  if not sp then return {ok = false, error = "create_failed"} end
  sp.disabled_by_script = true
  local amount = tonumber(args.pollution) or 50
  if amount > 0 then game.surfaces["nauvis"].pollute(sp.position, amount) end
  return {spawner = brief_of(sp), pollution = game.surfaces["nauvis"].get_pollution(sp.position),
          area = {x1 = scene.ox, y1 = scene.oy, x2 = scene.ox + SCENE_SLOT,
                  y2 = scene.oy + SCENE_SLOT}}
end

-- {}: removes every scene.
handlers.dev_scene_clear = function(args)
  local s = game.surfaces["nauvis"]
  local n = 0
  for _, scene in pairs(storage.dev_scenes or {}) do
    for _, e in pairs(s.find_entities_filtered{area = scene.area}) do
      if e.valid and e.type ~= "character" then
        e.destroy()
        n = n + 1
      end
    end
  end
  storage.dev_scenes, storage.dev_scene_next = {}, 0
  return {removed = n}
end

-- {x1, y1, x2, y2}: water tiles (collision layer water_tile) and entities (no characters) in the
-- area, counted by the game, to check ap_tiles against.
handlers.dev_tile_count = function(args)
  local s = game.surfaces["nauvis"]
  local area = {{args.x1, args.y1}, {args.x2, args.y2}}
  return {water = s.count_tiles_filtered{area = area, collision_mask = "water_tile"},
          resources = s.count_entities_filtered{area = area, type = "resource"},
          trees = s.count_entities_filtered{area = area, type = "tree"}}
end

-- Every tick: clear assembler outputs, keep the power rig running and add
-- up its engines' output.
local function measure_tick()
  local list = storage.dev_rigs
  if not list then return end
  for _, rig in pairs(list) do
    for _, am in ipairs(rig.clear_outputs) do
      if am.valid then am.get_inventory(defines.inventory.crafter_output).clear() end
    end
    if rig.kind == "power" and rig.boiler.valid then
      for _, e in ipairs(rig.engines) do rig.engine_j = rig.engine_j + e.energy_generated_last_tick end
      if game.tick % 10 == 0 then
        local fuel = rig.boiler.get_fuel_inventory()
        if fuel.get_item_count("coal") < 3 then
          rig.coal_inserted = rig.coal_inserted + fuel.insert{name = "coal", count = 5}
        end
        for _, am in ipairs(rig.assemblers) do
          local input = am.get_inventory(defines.inventory.crafter_input)
          if input.get_item_count("iron-plate") < 20 then input.insert{name = "iron-plate", count = 40} end
          am.get_inventory(defines.inventory.crafter_output).clear()
        end
      end
    end
  end
end

-- {ticks}: lets `ticks` game ticks pass, then pauses again (test set-up only: smelting between
-- commands while the run keeps the game paused; there is no wait action yet). Returns at once;
-- poll dev_ping until paused and tick >= until.
handlers.dev_run_ticks = function(args)
  local n = math.floor(tonumber(args.ticks) or 0)
  if n < 1 or n > 36000 then return {ok = false, error = "bad_args", detail = "ticks 1..36000"} end
  storage.dev_pause_at = game.tick + n
  game.tick_paused = false
  return {tick = game.tick, ["until"] = storage.dev_pause_at}
end

-- {speed}: game.speed for the test server (long e2e runs; decided 2026-12-08: up to 4x on the
-- test server, 1x on the player's client, where devtools is never active). It changes how fast
-- game time passes for everything alike, not what a tick does; ap_setup reports it into the
-- run's setup. Returns the speed before and after.
handlers.dev_speed = function(args)
  local s = tonumber(args.speed)
  if not s or s < 0.25 or s > 4 then
    return {ok = false, error = "bad_args", detail = "speed 0.25..4"}
  end
  local before = game.speed
  game.speed = s
  return {before = before, speed = game.speed, tick = game.tick}
end
------------------------------------------------------------------------------ charting (set-up)
-- The test server (no connected player) charts nothing: force.chart, chart_all and a powered
-- radar leave every chunk only "requested", and the player-less test character charts nothing as
-- it walks (measured on 2.1.25, 2026-12-08). claude-autopilot shows Claude only what the force has
-- charted, so tests and e2e set-up chart through here: each call asks the game to chart
-- (force.chart, which a server with a player would do) and marks the same chunks in
-- claude-autopilot's test interface (honesty.test_chart_mark), which is what the server's
-- observations then see. Set-up only, never in a player's game.
-- Map generation: the map is generated as a player's character moves (the land around it), but
-- not around the player-less test character: past the land generated at map creation (about 224
-- tiles around spawn on the test map) every chunk stays ungenerated, and walk_to there is refused
-- no_path (measured on 2.1.25, 2026-12-09). So charting here never marks a chunk that is not
-- generated (it generates it first), and following the character also asks for generation
-- FOLLOW_GENERATE_AHEAD chunks beyond the charted square, as a player's character would.

local CHUNK = 32
-- chunks generated beyond the followed (charted) square, asynchronously, so the walk stays inside
-- generated land however the character turns
local FOLLOW_GENERATE_AHEAD = 3

-- Generate (blocking) every chunk of [cx1..cx2] x [cy1..cy2] that is not generated yet; returns
-- how many were requested.
local function generate_chunks(surface, cx1, cy1, cx2, cy2)
  local n = 0
  for cx = cx1, cx2 do
    for cy = cy1, cy2 do
      if not surface.is_chunk_generated({cx, cy}) then
        surface.request_to_generate_chunks({cx * CHUNK + CHUNK / 2, cy * CHUNK + CHUNK / 2}, 0)
        n = n + 1
      end
    end
  end
  if n > 0 then surface.force_generate_chunk_requests() end
  return n
end

chart_box = function(surface, x1, y1, x2, y2)
  local force = game.forces["player"]
  local cx1, cy1 = math.floor(x1 / CHUNK), math.floor(y1 / CHUNK)
  local cx2, cy2 = math.ceil(x2 / CHUNK) - 1, math.ceil(y2 / CHUNK) - 1
  -- Claude's map never shows land that does not exist yet
  generate_chunks(surface, cx1, cy1, cx2, cy2)
  pcall(function() force.chart(surface, {{x1, y1}, {x2, y2}}) end)
  if not autopilot_interface() then return nil end
  return remote.call(AUTOPILOT, "chart", surface, cx1, cy1, cx2, cy2, false).marked
end

-- Chart `chunks` chunks around the test character's chunk (a client's character charts its
-- surroundings as it goes) and ask the game to generate FOLLOW_GENERATE_AHEAD chunks further
-- (a player's character has the map generated around it); only when its chunk changed, unless
-- `force_now`.
follow_chart = function(force_now)
  local r = storage.dev_chart_follow
  local c = test_character()
  if not r or not c then return end
  local cx, cy = math.floor(c.position.x / CHUNK), math.floor(c.position.y / CHUNK)
  local key = c.surface.name .. ":" .. cx .. "," .. cy
  if not force_now and storage.dev_chart_last == key then return end
  storage.dev_chart_last = key
  chart_box(c.surface, (cx - r) * CHUNK, (cy - r) * CHUNK, (cx + r + 1) * CHUNK,
            (cy + r + 1) * CHUNK)
  c.surface.request_to_generate_chunks(c.position, r + FOLLOW_GENERATE_AHEAD)
end

-- {x1, y1, x2, y2} (tiles) | {radius, x? = 0, y? = 0} (a square of that half-side): chart that
-- area for the run's force (surface?: its name, default nauvis). {follow = n}: from now on also chart n chunks around the test
-- character's chunk whenever it enters another chunk (0 or false: stop). {clear = true}: forget
-- every chunk charted through here first (and stop following unless follow is given). Returns
-- {marked (chunks now counted as charted), follow}.
handlers.dev_chart = function(args)
  local surface = game.surfaces[args.surface or "nauvis"]
  if surface == nil then return {ok = false, error = "bad_args", detail = "no surface " .. tostring(args.surface)} end
  if not autopilot_interface() then return {ok = false, error = "no_autopilot"} end
  local marked = nil
  if args.clear then
    marked = remote.call(AUTOPILOT, "chart", surface, nil, nil, nil, nil, true).marked
    storage.dev_chart_follow, storage.dev_chart_last = nil, nil
  end
  if args.x1 ~= nil then
    local x1, y1 = tonumber(args.x1), tonumber(args.y1)
    local x2, y2 = tonumber(args.x2), tonumber(args.y2)
    if not (x1 and y1 and x2 and y2) or x2 <= x1 or y2 <= y1 then
      return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2 (numbers)"}
    end
    marked = chart_box(surface, x1, y1, x2, y2)
  elseif args.radius ~= nil then
    local r = tonumber(args.radius)
    if not r or r <= 0 then return {ok = false, error = "bad_args", detail = "radius > 0"} end
    local x, y = tonumber(args.x) or 0, tonumber(args.y) or 0
    marked = chart_box(surface, x - r, y - r, x + r, y + r)
  end
  if args.follow ~= nil then
    local n = tonumber(args.follow)
    if args.follow == false or n == 0 then
      storage.dev_chart_follow = nil
    elseif not n or n < 0 or n > 8 or n ~= math.floor(n) then
      return {ok = false, error = "bad_args", detail = "follow: whole number of chunks 0..8"}
    else
      storage.dev_chart_follow = n
      marked = nil
      follow_chart(true)
    end
  end
  if marked == nil then marked = remote.call(AUTOPILOT, "chart", surface).marked end
  return {marked = marked, follow = storage.dev_chart_follow or 0}
end

-- {x1, y1, x2, y2}? (tiles; default every generated chunk): what the GAME has charted for the
-- player force, without the marks above: {chunks (generated), charted, requested}. For the
-- measurement that the test server charts nothing by itself. With a box, also every chunk of it:
-- {box_chunks, generated, on_map (Claude's map: the marks too), on_map_not_generated}.
handlers.dev_charted = function(args)
  local s, f = game.surfaces["nauvis"], game.forces["player"]
  local box = nil
  if args.x1 ~= nil then
    box = {math.floor(args.x1 / CHUNK), math.floor(args.y1 / CHUNK),
           math.ceil(args.x2 / CHUNK) - 1, math.ceil(args.y2 / CHUNK) - 1}
  end
  local n, charted, requested = 0, 0, 0
  for c in s.get_chunks() do
    if box == nil or (c.x >= box[1] and c.y >= box[2] and c.x <= box[3] and c.y <= box[4]) then
      n = n + 1
      if f.is_chunk_charted(s, c) then charted = charted + 1 end
      if f.is_chunk_requested_for_charting(s, c) then requested = requested + 1 end
    end
  end
  local out = {chunks = n, charted = charted, requested = requested, tick = game.tick}
  if box and autopilot_interface() then
    -- every chunk of the box: generated, on Claude's map (the game's charting or dev_chart's
    -- marks), and on the map but not generated (never, since dev_chart generates first)
    local total, gen, on_map, on_map_not_gen = 0, 0, 0, 0
    for cx = box[1], box[3] do
      for cy = box[2], box[4] do
        total = total + 1
        local g = s.is_chunk_generated({cx, cy})
        local m = remote.call(AUTOPILOT, "chunk_charted", s, cx, cy).charted
        if g then gen = gen + 1 end
        if m then on_map = on_map + 1 end
        if m and not g then on_map_not_gen = on_map_not_gen + 1 end
      end
    end
    out.box_chunks, out.generated, out.on_map, out.on_map_not_generated =
      total, gen, on_map, on_map_not_gen
  end
  return out
end

------------------------------------------------------------------------------ hand-craft parity
-- The test character has no player. The game takes the ingredients of its hand crafts out of the
-- item production statistics (consumption) but never adds the products (measured on 2.1.25: a
-- lab and its gears, cables, circuits and belts all at `produced` 0). A player's hand crafts are
-- counted, and the game's craft-item research triggers read those statistics: their totals for
-- the game, crafts made before the prerequisites included, checked once the prerequisites are
-- researched (measured: on_flow("copper-plate", 10) researched electronics; a lab counted before
-- steam-power researched automation-science-pack as soon as steam-power was). So a run on the
-- test server never got automation-science-pack from its hand-crafted lab. On a player's client
-- the game does all this itself and this mod is not loaded.
--
-- What devtools does: for the test character only, every finished hand craft (intermediates
-- included) adds its products to the force's item production statistics for the character's
-- surface; the game's own triggers then research the technology (on_research_finished fires).
-- Finished crafts are read from the crafting queue: between two looks, with nothing else
-- changing it, the game only takes crafts off its head. claude-autopilot's craft action, which
-- is the only thing that queues or cancels on this character, notifies through the
-- "autopilot-devtools" interface around begin_crafting / cancel_crafting ("before": count what
-- finished up to now, "after": take the changed queue as the new base without counting it).

local function queue_snapshot(c)
  local ok, q = pcall(function() return c.crafting_queue end)
  local out = {}
  for _, e in ipairs((ok and q) or {}) do out[#out + 1] = {recipe = e.recipe, count = e.count} end
  return out
end

-- Crafts finished between `old` and `new` ({recipe -> crafts}), or nil when `new` is not `old`
-- with crafts taken off its head (then the queue changed some other way: nothing is counted).
local function finished_crafts(old, new)
  local k = #old - #new -- entries finished whole
  if k < 0 then return nil end
  for j = 1, #new do
    local o, n = old[k + j], new[j]
    if n.recipe ~= o.recipe or (j == 1 and n.count > o.count) or (j > 1 and n.count ~= o.count) then
      return nil
    end
  end
  local done = {}
  for i = 1, k do done[old[i].recipe] = (done[old[i].recipe] or 0) + old[i].count end
  if #new > 0 and old[k + 1].count > new[1].count then
    local r = old[k + 1].recipe
    done[r] = (done[r] or 0) + old[k + 1].count - new[1].count
  end
  return done
end

local function count_products(c, done)
  local stats = c.force.get_item_production_statistics(c.surface)
  local counted = storage.dev_hand_crafted or {}
  storage.dev_hand_crafted = counted
  for recipe, crafts in pairs(done) do
    local proto = prototypes.recipe[recipe]
    for _, p in pairs(proto and proto.products or {}) do
      if p.type == "item" then
        local per = (p.amount or ((p.amount_min or 0) + (p.amount_max or 0)) / 2)
                    * (p.probability or 1) + (p.extra_count_fraction or 0)
        local n = math.floor(per * crafts + 0.5)
        if n > 0 then
          stats.on_flow(p.name, n)
          counted[p.name] = (counted[p.name] or 0) + n
        end
      end
    end
  end
end

-- Count what the test character finished since the last look; with `count` false, only look.
local function craft_watch(count)
  local c = test_character()
  local w = storage.dev_craft_watch
  if not c then
    storage.dev_craft_watch = nil
    return
  end
  local now = queue_snapshot(c)
  if count and w and w.unit == c.unit_number then
    local done = finished_crafts(w.queue, now)
    if done then
      count_products(c, done)
    else
      log("[autopilot-devtools] crafting queue changed unannounced; not counted")
    end
  end
  storage.dev_craft_watch = {unit = c.unit_number, queue = now}
end

remote.add_interface("autopilot-devtools", {
  -- claude-autopilot's drop_to_planet for the player-less test character: what the hub window's
  -- drop-to-planet button (LuaPlayer.land_on_planet) does for a player. The game keeps a
  -- character with no player in the hub for good (set_passenger, teleport and driving = false
  -- leave it there: measured on 2.1.25, 2026-12-14), so the stand-in puts a copy of it (its
  -- inventory and all) into a cargo pod of the hub and removes the one in the hub; the pod
  -- flies down by the game's rules (to a cargo landing pad if the planet has one, else to the
  -- ground) and the copy is the test character from now on. Test tooling only.
  drop_test_character = function(character, planet)
    if character == nil or not character.valid or character ~= test_character() then return false end
    local hub = character.hub
    if hub == nil then return false end
    local pl = game.planets[planet]
    if pl == nil then return false end
    local surface = pl.surface or pl.create_surface()
    local pod = hub.create_cargo_pod()
    if pod == nil then return false end
    local copy = character.clone{position = hub.position, surface = hub.surface, force = character.force}
    if copy == nil then pod.destroy() return false end
    pod.set_passenger(copy)
    if pod.get_passenger() ~= copy then copy.destroy() pod.destroy() return false end
    character.destroy()
    storage.test_character = copy
    if autopilot_interface() then remote.call(AUTOPILOT, "set_character", copy) end
    pod.cargo_pod_destination = {type = defines.cargo_destination.surface, surface = surface}
    return true
  end,
  -- claude-autopilot's craft action, around its own changes to a character's crafting queue.
  crafting_queue_changing = function(character, phase)
    if character == nil or character ~= test_character() then return end
    craft_watch(phase == "before")
  end,
})

-- {}: test set-up between tests: cancels the test character's whole crafting queue (the game
-- gives the ingredients back; crafts queued in the background by one test would otherwise go on
-- in the next, since a run's end leaves the queue to the player). Finished crafts up to now are
-- counted for parity first. -> {cancelled = crafts}
handlers.dev_clear_crafting = function()
  local c = test_character()
  if not c then return {cancelled = 0} end
  craft_watch(true)
  local n = 0
  for _ = 1, 1000 do
    local q = c.crafting_queue
    if q == nil or #q == 0 then break end
    local e = q[#q]
    n = n + (e.prerequisite and 0 or e.count)
    c.cancel_crafting{index = e.index, count = e.count}
  end
  craft_watch(false)
  return {cancelled = n}
end

-- {}: what devtools added to the production statistics for the test character's hand crafts.
handlers.dev_hand_crafted = function()
  return {counted = storage.dev_hand_crafted or {}}
end

script.on_event(defines.events.on_tick, function()
  respawn_tick()
  craft_watch(true)
  measure_tick()
  follow_chart(false)
  if storage.dev_tracking then
    local c = test_character()
    local t = storage.dev_track
    if c and t and #t < 36000 then
      t[#t + 1] = {tick = game.tick, x = c.position.x, y = c.position.y}
    end
  end
  science_tick()
  io_tick()
  local at = storage.dev_pause_at
  if at and game.tick >= at then
    storage.dev_pause_at = nil
    game.tick_paused = true
  end
end)

------------------------------------------------------------------------------ judges (e2e)
-- Test tooling only (green-science plan, Task 13): the e2e scenarios' judges read the world (all
-- of it, not only what the run's map shows), never change it; dev_revive_ghosts and
-- dev_blueprint_paste are set-up for the blueprint copy check on the test server (a decision in
-- the plan), never used in a run Claude plays. dev_e2e_trunk is the fake-Claude scenarios'
-- fixture (script power and an infinity-fed trunk belt), likewise test set-up only.

local function recipe_of(e)
  local ok, r = pcall(function() return e.get_recipe() end)
  local name = ok and r and r.name or nil
  if name == nil and e.type == "furnace" then
    local okp, pr = pcall(function() return e.previous_recipe end)
    if okp and pr then
      name = type(pr.name) == "string" and pr.name or (pr.name and pr.name.name) or nil
    end
  end
  return name
end

local STATUS_NAMES = {}
for k, v in pairs(defines.entity_status) do STATUS_NAMES[v] = k end

local function area_of(args)
  if args.x1 == nil then return nil end
  local x1, y1, x2, y2 = tonumber(args.x1), tonumber(args.y1), tonumber(args.x2), tonumber(args.y2)
  if not (x1 and y1 and x2 and y2) or x2 <= x1 or y2 <= y1 then return false end
  return {{x1, y1}, {x2, y2}}
end

-- The machines of the player force on `recipe` (in `area` if given): unit_number ->
-- {pf = products_finished, status, built (tagged as built by the run)}.
local function science_sample(recipe, area)
  local s = game.surfaces["nauvis"]
  local out = {}
  local q = {type = {"assembling-machine", "furnace"}, force = "player"}
  if area then q.area = area end
  local built = storage.dev_built or {}
  for _, e in pairs(s.find_entities_filtered(q)) do
    if e.valid and e.unit_number and recipe_of(e) == recipe then
      out[e.unit_number] = {pf = e.products_finished or 0, status = STATUS_NAMES[e.status],
                            built = built[e.unit_number] ~= nil, name = e.name}
    end
  end
  return out
end

local function produced_count(item)
  local stats = game.forces["player"].get_item_production_statistics(game.surfaces["nauvis"])
  return stats.get_input_count(item)
end

local function per_craft(recipe, item)
  local r = prototypes.recipe[recipe]
  local n = 0
  for _, p in pairs(r and r.products or {}) do
    if p.name == item then n = n + (p.amount or ((p.amount_min or 0) + (p.amount_max or 0)) / 2) end
  end
  return n > 0 and n or 1
end

local function science_result(c)
  local crafts, by_status, working, tagged, untagged, new, gone, active = 0, {}, 0, 0, 0, 0, 0, 0
  local total = 0
  for u, m in pairs(c.after) do
    total = total + 1
    local before = c.before[u]
    local d = m.pf - (before and before.pf or 0)
    if before == nil then new = new + 1 end
    if d > 0 then active = active + 1 end
    crafts = crafts + d
    local st = m.status or "unknown"
    by_status[st] = (by_status[st] or 0) + 1
    if st == "working" then working = working + 1 end
    if m.built then tagged = tagged + 1 else untagged = untagged + 1 end
  end
  for u in pairs(c.before) do if c.after[u] == nil then gone = gone + 1 end end
  local seconds = (c.end_tick - c.start_tick) / 60
  local products = crafts * c.per_craft
  local produced = c.produced_after - c.produced_before
  return {id = c.id, item = c.item, recipe = c.recipe, seconds = seconds,
          start_tick = c.start_tick, end_tick = c.end_tick, area = c.area_args,
          crafts = crafts, products = products, products_per_craft = c.per_craft,
          rate_per_s = seconds > 0 and math.floor(products / seconds * 10000 + 0.5) / 10000 or nil,
          production = {produced = produced,
                        rate_per_s = seconds > 0 and math.floor(produced / seconds * 10000 + 0.5) / 10000 or nil},
          machines = {total = total, working = working, active = active, by_status = by_status,
                      placed_by_run = tagged, not_placed_by_run = untagged, new = new, gone = gone}}
end

-- Every tick: a science check whose window is over takes its end sample (exactly at its end tick,
-- however late it is read).
science_tick = function()
  local checks = storage.dev_science
  if not checks then return end
  for _, c in pairs(checks) do
    if not c.result and game.tick >= c.end_tick then
      c.after = science_sample(c.recipe, c.area)
      c.produced_after = produced_count(c.item)
      c.end_tick = game.tick
      c.result = science_result(c)
      c.before, c.after = nil, nil
    end
  end
end

-- {item, seconds? = 600, recipe? = item, x1?, y1?, x2?, y2?}: start a judge window: the machines
-- of the player force on `recipe` (in the area if given) are sampled now and again `seconds` game
-- seconds later (on_tick, whether or not anyone reads). Returns {id, start_tick, end_tick}.
-- {id}: {pending = true, tick, end_tick} until then, else the result: crafts (sum over machines of
-- products_finished gained in the window; a machine gone takes its count with it, a new one
-- counts from zero), products (x products per craft), rate_per_s, production {produced: the
-- force's production statistics for the item over the window (hand crafting included),
-- rate_per_s}, machines {total, working (status at the end), active (made anything),
-- by_status, placed_by_run (tagged by a build event), not_placed_by_run, new, gone}.
-- The game must run for the window to pass: e2e lets it (dev_run_ticks when the run keeps it
-- paused).
handlers.dev_science_check = function(args)
  storage.dev_science = storage.dev_science or {}
  if args.id ~= nil then
    local c = storage.dev_science[tonumber(args.id) or -1]
    if c == nil then return {ok = false, error = "bad_args", detail = "unknown id"} end
    if not c.result then return {pending = true, id = c.id, tick = game.tick, end_tick = c.end_tick} end
    return c.result
  end
  local item = args.item
  if type(item) ~= "string" or not prototypes.item[item] then
    return {ok = false, error = "bad_args", detail = "item must be an item name"}
  end
  local recipe = args.recipe or item
  if not prototypes.recipe[recipe] then
    return {ok = false, error = "bad_args", detail = "unknown recipe " .. tostring(recipe)}
  end
  local seconds = tonumber(args.seconds) or 600
  if seconds <= 0 or seconds > 36000 then
    return {ok = false, error = "bad_args", detail = "seconds 1..36000"}
  end
  local area = area_of(args)
  if area == false then return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2"} end
  local id = (storage.dev_science_next or 0) + 1
  storage.dev_science_next = id
  local c = {id = id, item = item, recipe = recipe, area = area, per_craft = per_craft(recipe, item),
             area_args = area and {x1 = area[1][1], y1 = area[1][2], x2 = area[2][1], y2 = area[2][2]} or nil,
             start_tick = game.tick, end_tick = game.tick + math.floor(seconds * 60 + 0.5),
             before = science_sample(recipe, area), produced_before = produced_count(item)}
  storage.dev_science[id] = c
  local n = 0
  for _ in pairs(c.before) do n = n + 1 end
  return {id = id, start_tick = c.start_tick, end_tick = c.end_tick, machines = n}
end

-- Attacks on the player force since the last reset (dev_pollution_report {reset = true}): hits
-- (damage events by the enemy force on a building or character), attacked (distinct entities),
-- lost (buildings and characters the enemy force destroyed, by name).
local function attacks()
  storage.dev_attacks = storage.dev_attacks or {since = game.tick, hits = 0, attacked = {},
                                                attacked_n = 0, lost = 0, lost_by_name = {}}
  return storage.dev_attacks
end

local function enemy_of_player(force)
  return force ~= nil and force.valid and force.name == "enemy"
end

script.on_event(defines.events.on_entity_damaged, function(ev)
  local e = ev.entity
  if not (e and e.valid) or e.force.name ~= "player" or not enemy_of_player(ev.force) then return end
  local a = attacks()
  a.hits = a.hits + 1
  local key = e.unit_number or (e.name .. "@" .. e.position.x .. "," .. e.position.y)
  if not a.attacked[key] then
    a.attacked[key] = true
    a.attacked_n = a.attacked_n + 1
  end
end)

------------------------------------------------------------------------------ respawn emulation
-- Test-only. A player's character that dies leaves a character-corpse holding its inventory (the
-- game does that for the player-less test character too: measured on 2.1.25) and the player
-- respawns at the force's spawn position after the respawn time (the character prototype's
-- respawn_time: 10 s). The server has no player, so nothing respawns the test character: devtools
-- does, honestly in time: when the test character dies, a new one is created at the spawn
-- position once respawn_time of game time has passed (game time passes only while the game runs:
-- the run's `wait`), and claude-autopilot's test interface is told both (respawn_pending, then
-- set_character), so its runner sees a dead character and then the new one. The corpse is the
-- game's own and is left alone.

local function respawn_ticks(e)
  local ok, t = pcall(function() return prototypes.entity[e.name].respawn_time end)
  return math.floor(((ok and t) or 10) * 60 + 0.5)
end

local function on_test_character_died(e)
  local at = game.tick + respawn_ticks(e)
  storage.dev_respawn = {tick = at, surface = e.surface, force = e.force}
  if autopilot_interface() then
    remote.call(AUTOPILOT, "respawn_pending", at, e.surface, e.force)
  end
end

respawn_tick = function()
  local r = storage.dev_respawn
  if r == nil or game.tick < r.tick then return end
  storage.dev_respawn = nil
  local surface, force = r.surface, r.force
  if not (surface and surface.valid and force and force.valid) then return end
  local spawn = force.get_spawn_position(surface)
  local pos = surface.find_non_colliding_position("character", spawn, 32, 0.5) or spawn
  local c = surface.create_entity{name = "character", position = pos, force = force}
  if not c then
    log("[autopilot-devtools] respawn: could not create the test character")
    return
  end
  storage.test_character = c
  if autopilot_interface() then remote.call(AUTOPILOT, "set_character", c) end
end

script.on_event(defines.events.on_entity_died, function(ev)
  local e = ev.entity
  if e and e.valid and e == storage.test_character then on_test_character_died(e) end
  if not (e and e.valid) or e.force.name ~= "player" or not enemy_of_player(ev.force) then return end
  local a = attacks()
  a.lost = a.lost + 1
  a.lost_by_name[e.name] = (a.lost_by_name[e.name] or 0) + 1
end)

-- {reset? = false}: pollution and biters, the whole surface (a judge: not limited to what the
-- run's map shows): total pollution, generated and polluted chunks, the most polluted chunk, the
-- polluted chunk farthest from the player force's spawn (how far the cloud reaches), spawners
-- (count, nearest, those standing in a polluted chunk: count and the nearest), attacks and losses
-- since the counters' reset (`since` tick), the enemy's evolution factor (and its pollution and
-- time parts). reset = true zeroes the attack counters after reporting.
handlers.dev_pollution_report = function(args)
  local s = game.surfaces["nauvis"]
  local spawn = game.forces["player"].get_spawn_position(s)
  local function d(p) return math.sqrt((p.x - spawn.x) ^ 2 + (p.y - spawn.y) ^ 2) end
  local chunks, polluted, farthest, most = 0, 0, nil, nil
  for c in s.get_chunks() do
    chunks = chunks + 1
    local centre = {x = c.x * 32 + 16, y = c.y * 32 + 16}
    local p = s.get_pollution(centre)
    if p > 0 then
      polluted = polluted + 1
      local dist = d(centre)
      if farthest == nil or dist > farthest.distance then
        farthest = {position = centre, distance = round(dist), pollution = round(p)}
      end
      if most == nil or p > most.pollution then most = {position = centre, pollution = round(p)} end
    end
  end
  local sp = {count = 0, polluted = 0}
  for _, e in pairs(s.find_entities_filtered{type = "unit-spawner"}) do
    if e.valid then
      sp.count = sp.count + 1
      local dist = d(e.position)
      if sp.nearest == nil or dist < sp.nearest.distance then
        sp.nearest = {name = e.name, position = pos_of(e.position), distance = round(dist)}
      end
      local p = s.get_pollution(e.position)
      if p > 0 then
        sp.polluted = sp.polluted + 1
        if sp.nearest_polluted == nil or dist < sp.nearest_polluted.distance then
          sp.nearest_polluted = {name = e.name, position = pos_of(e.position),
                                 distance = round(dist), pollution = round(p)}
        end
      end
    end
  end
  local a = attacks()
  local enemy = game.forces["enemy"]
  local evo = {}
  pcall(function() evo.factor = round(enemy.get_evolution_factor(s)) end)
  pcall(function() evo.by_pollution = round(enemy.get_evolution_factor_by_pollution(s)) end)
  pcall(function() evo.by_time = round(enemy.get_evolution_factor_by_time(s)) end)
  pcall(function() evo.by_killing_spawners = round(enemy.get_evolution_factor_by_killing_spawners(s)) end)
  local out = {tick = game.tick, spawn = pos_of(spawn), total = round(s.get_total_pollution()),
               chunks = chunks, polluted_chunks = polluted, farthest = farthest, most = most,
               spawners = sp, evolution = evo,
               attacks = {since = a.since, hits = a.hits, attacked = a.attacked_n, lost = a.lost,
                          lost_by_name = a.lost_by_name}}
  if args.reset then storage.dev_attacks = nil; attacks() end
  return out
end

-- {x1, y1, x2, y2}: revive every entity ghost of the player force in the area (as robots
-- would build them; set-up for the blueprint copy check only: no items used, no build event).
-- Returns revived (by name), failed (by name: something in the way).
handlers.dev_revive_ghosts = function(args)
  local area = area_of(args)
  if not area then return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2"} end
  local s = game.surfaces["nauvis"]
  local revived, failed, n, nf = {}, {}, 0, 0
  -- twice: a ghost that needs another (an underground belt's pair) may revive on the second pass
  for _ = 1, 2 do
    for _, g in pairs(s.find_entities_filtered{area = area, type = "entity-ghost", force = "player"}) do
      if g.valid then
        local name = g.ghost_name
        local _, e = g.revive{raise_revive = false}
        if e and e.valid then
          revived[name] = (revived[name] or 0) + 1
          n = n + 1
        end
      end
    end
  end
  for _, g in pairs(s.find_entities_filtered{area = area, type = "entity-ghost", force = "player"}) do
    failed[g.ghost_name] = (failed[g.ghost_name] or 0) + 1
    nf = nf + 1
  end
  return {revived = revived, revived_count = n, failed = failed, failed_count = nf}
end

-- {x1, y1, x2, y2, dx, dy}: a player's copy and paste, for the blueprint copy check on the test
-- server: a blueprint of the player force's buildings in the area (as the blueprint tool takes
-- them: recipes, directions, inserter and chest settings; no items inside), built as ghosts moved
-- dx, dy whole tiles (build_mode forced: trees and rocks in the way are marked, not built over).
-- Returns blueprinted (count, by name), ghosts (count), offset (where the first entity's ghost
-- landed relative to it: dx, dy when the paste lined up), the pasted area. Revive the ghosts with
-- dev_revive_ghosts. clear = n (tiles): first the pasted area and n tiles around it are cleared of
-- trees, rocks and items on the ground (removed, nothing mined; set-up on a spot dev_free_spot
-- chose: no player buildings there), with `cleared` counts.
handlers.dev_blueprint_paste = function(args)
  local area = area_of(args)
  local dx, dy = tonumber(args.dx), tonumber(args.dy)
  if not area or not dx or not dy or dx ~= math.floor(dx) or dy ~= math.floor(dy) then
    return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2, whole dx, dy"}
  end
  local s, force = game.surfaces["nauvis"], game.forces["player"]
  local cleared = nil
  if tonumber(args.clear) then
    local m = tonumber(args.clear)
    local c = {{area[1][1] + dx - m, area[1][2] + dy - m}, {area[2][1] + dx + m, area[2][2] + dy + m}}
    s.request_to_generate_chunks({(c[1][1] + c[2][1]) / 2, (c[1][2] + c[2][2]) / 2},
                                 math.ceil(math.max(c[2][1] - c[1][1], c[2][2] - c[1][2]) / 64) + 1)
    s.force_generate_chunk_requests()
    cleared = {}
    for _, e in pairs(s.find_entities_filtered{area = c, type = {"tree", "simple-entity", "item-entity",
                                                                  "corpse", "fish"}}) do
      if e.valid then
        cleared[e.type] = (cleared[e.type] or 0) + 1
        e.destroy()
      end
    end
  end
  -- a hair inside the area: what only touches its edge (a belt beside it) is not taken
  local inner = {{area[1][1] + 0.05, area[1][2] + 0.05}, {area[2][1] - 0.05, area[2][2] - 0.05}}
  local inv = game.create_inventory(1)
  local ok, res = pcall(function()
    local stack = inv[1]
    stack.set_stack{name = "blueprint", count = 1}
    stack.create_blueprint{surface = s, force = force, area = inner, always_include_tiles = false,
                           include_entities = true, include_modules = true, include_fuel = false}
    local bp = stack.get_blueprint_entities() or {}
    if #bp == 0 then return {ok = false, error = "empty_blueprint"} end
    local names = {}
    for _, b in pairs(bp) do names[b.name] = (names[b.name] or 0) + 1 end
    -- build_blueprint puts the blueprint's centre at `position`: aim at the centre of the
    -- blueprinted buildings' boxes moved dx, dy; then measure where the first building (in
    -- name, x, y order) landed against where it should, and if the grid snapped it elsewhere,
    -- take the ghosts back and build again corrected
    local world = {}
    local x1, y1, x2, y2 = math.huge, math.huge, -math.huge, -math.huge
    for _, e in pairs(s.find_entities_filtered{area = inner, force = force}) do
      if e.valid and names[e.name] then
        world[#world + 1] = e
        local b = e.bounding_box
        x1, y1 = math.min(x1, b.left_top.x), math.min(y1, b.left_top.y)
        x2, y2 = math.max(x2, b.right_bottom.x), math.max(y2, b.right_bottom.y)
      end
    end
    local fw = nil
    for _, e in pairs(world) do
      local p = e.position
      if fw == nil or e.name < fw.name or (e.name == fw.name and
         (p.x < fw.p.x or (p.x == fw.p.x and p.y < fw.p.y))) then
        fw = {name = e.name, p = {x = p.x, y = p.y}}
      end
    end
    if fw == nil then return {ok = false, error = "no_match"} end
    local target = {x = fw.p.x + dx, y = fw.p.y + dy}
    local function build(at, mode)
      local ghosts = stack.build_blueprint{surface = s, force = force, position = at,
                                           build_mode = mode, skip_fog_of_war = false} or {}
      local landed, best_d = nil, nil
      for _, g in pairs(ghosts) do
        if g.valid and g.ghost_name == fw.name then
          local d = math.abs(g.position.x - target.x) + math.abs(g.position.y - target.y)
          if best_d == nil or d < best_d then
            best_d = d
            landed = {x = g.position.x, y = g.position.y}
          end
        end
      end
      return ghosts, landed
    end
    local at = {x = (x1 + x2) / 2 + dx, y = (y1 + y2) / 2 + dy}
    local ghosts, landed = build(at, defines.build_mode.normal)
    if landed == nil or landed.x ~= target.x or landed.y ~= target.y then
      for _, g in pairs(ghosts) do if g.valid then g.destroy() end end
      if landed == nil then return {ok = false, error = "paste_missed", at = at} end
      at = {x = at.x + target.x - landed.x, y = at.y + target.y - landed.y}
      ghosts, landed = build(at, defines.build_mode.forced)
    end
    landed = landed and {x = landed.x - fw.p.x, y = landed.y - fw.p.y} or nil
    return {blueprinted = #bp, by_name = names, ghosts = #(ghosts or {}), offset = landed,
            pasted = {x1 = area[1][1] + dx, y1 = area[1][2] + dy, x2 = area[2][1] + dx,
                      y2 = area[2][2] + dy}, cleared = cleared}
  end)
  inv.destroy()
  if not ok then return {ok = false, error = "lua_error", detail = tostring(res)} end
  return res
end

------------------------------------------------------------------------------ copy check: spot, inputs, feed, power
-- Set-up for the blueprint copy check (test server only, never in a run Claude plays): where a
-- paste of Claude's module can go (dev_free_spot), how the module is fed and drained across its
-- bbox edge (dev_module_io, sampled from the live belts), the same supply at the paste
-- (dev_paste_feed: infinity chests, loaders, belts; the module itself is untouched) and script
-- power for the paste (dev_paste_power). Together they check the module, not Claude's play.

local DIR_VEC = {[defines.direction.north] = {0, -1}, [defines.direction.east] = {1, 0},
                 [defines.direction.south] = {0, 1}, [defines.direction.west] = {-1, 0}}
local function vec_dir(x, y)
  if x == 0 and y == -1 then return defines.direction.north end
  if x == 1 and y == 0 then return defines.direction.east end
  if x == 0 and y == 1 then return defines.direction.south end
  if x == -1 and y == 0 then return defines.direction.west end
  return nil
end

local function box_of(args)
  local a = area_of(args)
  if not a then return nil end
  return {x1 = a[1][1], y1 = a[1][2], x2 = a[2][1], y2 = a[2][2]}
end

local function in_box(p, b) return p.x >= b.x1 and p.x < b.x2 and p.y >= b.y1 and p.y < b.y2 end
local function grow(b, m) return {x1 = b.x1 - m, y1 = b.y1 - m, x2 = b.x2 + m, y2 = b.y2 + m} end
local function shift(b, dx, dy) return {x1 = b.x1 + dx, y1 = b.y1 + dy, x2 = b.x2 + dx, y2 = b.y2 + dy} end
local function area_box(b) return {{b.x1, b.y1}, {b.x2, b.y2}} end
local function tile_at(p) return {x = math.floor(p.x) + 0.5, y = math.floor(p.y) + 0.5} end

-- Whether Claude's map shows chunk (cx, cy): the game's charting, or dev_chart's marks (through
-- claude-autopilot's test interface).
local function chunk_charted(s, cx, cy)
  local ok, v = pcall(function() return game.forces["player"].is_chunk_charted(s, {x = cx, y = cy}) end)
  if ok and v then return true end
  if autopilot_interface() then
    local okr, r = pcall(remote.call, AUTOPILOT, "chunk_charted", s, cx, cy)
    return okr and type(r) == "table" and r.charted == true
  end
  return false
end

local WATER_TILES = {"water", "deepwater", "water-green", "deepwater-green", "water-shallow",
                     "water-mud", "water-wube"}

-- Why the region (a box in tiles) is no place for a paste, or nil: a chunk Claude's map doesn't
-- show, a building of the player force (characters aside), an enemy, a cliff, water, the map's edge.
local function region_problem(s, r)
  for cy = math.floor(r.y1 / CHUNK), math.ceil(r.y2 / CHUNK) - 1 do
    for cx = math.floor(r.x1 / CHUNK), math.ceil(r.x2 / CHUNK) - 1 do
      if not chunk_charted(s, cx, cy) then return "uncharted" end
    end
  end
  s.request_to_generate_chunks({(r.x1 + r.x2) / 2, (r.y1 + r.y2) / 2},
                               math.ceil(math.max(r.x2 - r.x1, r.y2 - r.y1) / 64) + 1)
  s.force_generate_chunk_requests()
  local area = area_box(r)
  for _, e in pairs(s.find_entities_filtered{area = area, force = "player"}) do
    if e.valid and e.type ~= "character" then return "player_entities" end
  end
  if #s.find_entities_filtered{area = area, force = "enemy", limit = 1} > 0 then return "enemies" end
  if #s.find_entities_filtered{area = area, type = "cliff", limit = 1} > 0 then return "cliffs" end
  local okw, n = pcall(function()
    return s.count_tiles_filtered{area = area, collision_mask = "water_tile", limit = 1}
  end)
  if not okw then n = s.count_tiles_filtered{area = area, name = WATER_TILES, limit = 1} end
  if n > 0 then return "water" end
  if s.count_tiles_filtered{area = area, name = "out-of-map", limit = 1} > 0 then return "out_of_map" end
  return nil
end

-- {x1, y1, x2, y2, margin? = 10, step? = 8, tries? = 25}: a free spot for a paste of the module
-- in the box: offsets east, south, west, north (in that order) at growing distances (the first
-- one clears the box and its margin, then `step` tiles more each round; even whole tiles), the
-- first whose moved box plus `margin` tiles around it is charted (Claude's map), generated, and
-- has no player-force entity (characters aside), enemy, cliff, water or map edge. Returns
-- {offset {dx, dy}, pasted (the moved box), region, checked, rejected {reason = count}}, or
-- error no_free_spot.
handlers.dev_free_spot = function(args)
  local b = box_of(args)
  if not b then return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2"} end
  local margin = tonumber(args.margin) or 10
  local step = tonumber(args.step) or 8
  local tries = tonumber(args.tries) or 25
  local s = game.surfaces["nauvis"]
  local w, h = b.x2 - b.x1, b.y2 - b.y1
  local function even(v) return 2 * math.ceil(v / 2) end
  local rejected, checked = {}, 0
  for j = 0, tries - 1 do
    local ex, ey = even(w + margin + j * step), even(h + margin + j * step)
    for _, o in ipairs({{ex, 0}, {0, ey}, {-ex, 0}, {0, -ey}}) do
      checked = checked + 1
      local pasted = shift(b, o[1], o[2])
      local region = grow(pasted, margin)
      local why = region_problem(s, region)
      if why == nil then
        return {offset = {dx = o[1], dy = o[2]}, pasted = pasted, region = region,
                checked = checked, rejected = rejected, margin = margin}
      end
      rejected[why] = (rejected[why] or 0) + 1
    end
  end
  return {ok = false, error = "no_free_spot", checked = checked, rejected = rejected}
end

local BELTS = {"transport-belt", "underground-belt", "splitter"}
local IS_BELT = {["transport-belt"] = true, ["underground-belt"] = true, splitter = true}
local BELT_TIERS = {"transport-belt", "fast-transport-belt", "express-transport-belt", "turbo-transport-belt"}

-- The plain belt of the same speed as `name` (a belt, underground belt or splitter).
local function belt_of(name)
  local p = prototypes.entity[name]
  if p and p.type == "transport-belt" then return name end
  for _, b in ipairs(BELT_TIERS) do
    local q = prototypes.entity[b]
    if q and p and q.belt_speed == p.belt_speed then return b end
  end
  return "transport-belt"
end

local function lane_rate(name)
  local p = prototypes.entity[name]
  return p and p.belt_speed and round(p.belt_speed * 60 * 4) or nil
end

local function brief(e)
  local out = {name = e.name, x = e.position.x, y = e.position.y, direction = e.direction,
               dir = DIR_NAMES[e.direction]}
  if e.type == "underground-belt" then out.type = e.belt_to_ground_type end
  return out
end

-- How the lanes of a belt tile e flowing into a belt tile i land on i's lanes: same (straight on,
-- or i curves from e), or all onto i's left / right lane (e side-loads i).
local function lane_map(e, i)
  if e.type == "underground-belt" or i.type ~= "transport-belt" then return "same" end
  local d = DIR_VEC[i.direction]
  if not d then return "same" end
  local rx = math.floor(e.position.x) - math.floor(i.position.x)
  local ry = math.floor(e.position.y) - math.floor(i.position.y)
  if rx == -d[1] and ry == -d[2] then return "same" end
  if i.belt_shape ~= "straight" then return "same" end
  if rx == d[2] and ry == -d[1] then return "left" end
  return "right"
end

local function add_contents(acc, contents)
  for _, c in pairs(contents or {}) do
    local name = c.name
    if type(name) ~= "string" and name then name = name.name end
    if name then acc[name] = (acc[name] or 0) + (c.count or 0) end
  end
end

local function inv_contents(e)
  local out = {}
  for _, id in ipairs({defines.inventory.chest, defines.inventory.assembling_machine_output,
                       defines.inventory.furnace_result}) do
    local ok, inv = pcall(function() return e.get_inventory(id) end)
    if ok and inv then add_contents(out, inv.get_contents()) end
  end
  return out
end

-- One sample of an io check: what each belt lane, inserter hand and source container holds.
local function io_sample(c)
  c.samples = c.samples + 1
  for _, t in pairs(c.lane_watch) do
    if t.entity.valid then
      for k = 1, 2 do
        local ok, line = pcall(function() return t.entity.get_transport_line(k) end)
        if ok and line then add_contents(t.lanes[k], line.get_contents()) end
      end
    end
  end
  for _, w in pairs(c.item_watch) do
    if w.inserter and w.inserter.valid then
      local hs = w.inserter.held_stack
      if hs and hs.valid_for_read then w.items[hs.name] = (w.items[hs.name] or 0) + hs.count end
    end
    if w.source and w.source.valid then add_contents(w.items, inv_contents(w.source)) end
  end
  for _, f in pairs(c.fluid_watch) do
    if f.entity.valid then
      local fl = f.entity.fluidbox[f.index]
      if fl then f.fluids[fl.name] = (f.fluids[fl.name] or 0) + fl.amount end
    end
  end
end

local function lanes_avg(t, n)
  local out = {left = {}, right = {}}
  for k, side in ipairs({"left", "right"}) do
    for item, v in pairs(t.lanes[k]) do out[side][item] = round(v / math.max(n, 1)) end
  end
  return out
end

local function io_result(c)
  local n = c.samples
  local r = c.static
  for _, t in pairs(c.lane_watch) do
    local l = lanes_avg(t, n)
    for _, target in pairs(t.into) do target.lanes = l end
  end
  for _, w in pairs(c.item_watch) do
    local items = {}
    for k, v in pairs(w.items) do items[k] = round(v / math.max(n, 1)) end
    w.into.items = items
  end
  for _, f in pairs(c.fluid_watch) do
    local best, amount = nil, -1
    for k, v in pairs(f.fluids) do if v > amount then best, amount = k, v end end
    f.into.fluid = best
  end
  r.samples = n
  r.end_tick = game.tick
  return r
end

io_tick = function()
  local checks = storage.dev_io
  if not checks then return end
  for _, c in pairs(checks) do
    if not c.result then
      if game.tick >= c.next_tick then
        io_sample(c)
        c.next_tick = game.tick + c.every
      end
      if game.tick >= c.end_tick then
        c.result = io_result(c)
        c.lane_watch, c.item_watch, c.fluid_watch = nil, nil, nil
      end
    end
  end
end

-- {x1, y1, x2, y2, seconds? = 30, band? = 2}: how the module in the box is fed and drained across
-- its edge, from the live world (the player force's buildings in the box and `band` tiles around
-- it), with what flows sampled every 5 ticks for `seconds` game seconds. Returns {id}; {id} ->
-- pending until then, else:
--   belts: the outside belts to rebuild at a paste (mirror: every belt within the band upstream
--     of a crossing or of a belt an inside inserter picks from), heads (where that supply enters
--     the band: lanes {left, right} = {item = average count on the lane}, lane_rate items/s,
--     feed_belt), crossings (outside belt -> inside belt: at, into, map: same | left | right,
--     lanes, path: the belts it runs on inside, each with its map from the one before), picked (outside belts inside inserters pick from);
--   sources: an inside inserter picking from an outside container or machine ({at, items}), an
--     outside inserter dropping into the box ({inserter, source_at, items});
--   fluids: outside pipes connected to the box ({entity, feed_at, fluid});
--   outputs: belts leaving the box (belt: {from, at, direction}; underground: {exit}), inserters
--     dropping outside (drain: {at}; inserter: an outside one taking from the box);
--   unsupported: crossings not rebuilt (other fluid buildings, loaders).
-- The game must run for the window to pass.
handlers.dev_module_io = function(args)
  storage.dev_io = storage.dev_io or {}
  if args.id ~= nil then
    local c = storage.dev_io[tonumber(args.id) or -1]
    if c == nil then return {ok = false, error = "bad_args", detail = "unknown id"} end
    if not c.result then return {pending = true, id = c.id, tick = game.tick, end_tick = c.end_tick} end
    return c.result
  end
  local b = box_of(args)
  if not b then return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2"} end
  local seconds = tonumber(args.seconds) or 30
  if seconds <= 0 or seconds > 600 then return {ok = false, error = "bad_args", detail = "seconds 1..600"} end
  local bw = tonumber(args.band) or 2
  local s = game.surfaces["nauvis"]
  local band = grow(b, bw)
  local function inside(e) return in_box(e.position, b) end
  local function in_band(e) return in_box(e.position, band) and not in_box(e.position, b) end
  local r = {bbox = b, band = band, belts = {mirror = {}, heads = {}, crossings = {}, picked = {}},
             sources = {}, fluids = {}, outputs = {}, unsupported = {}}
  local lane_watch, item_watch, fluid_watch = {}, {}, {}
  local function watch_lanes(e, target)
    local t = lane_watch[e.unit_number]
    if not t then
      t = {entity = e, lanes = {{}, {}}, into = {}}
      lane_watch[e.unit_number] = t
    end
    t.into[#t.into + 1] = target
  end
  local seeds = {}
  for _, e in pairs(s.find_entities_filtered{area = area_box(band), type = BELTS, force = "player"}) do
    if inside(e) then
      for _, o in pairs(e.belt_neighbours.outputs or {}) do
        if not inside(o) then
          local d = DIR_VEC[e.direction]
          r.outputs[#r.outputs + 1] = {kind = "belt", from = brief(e), at = tile_at(o.position),
                                       direction = e.direction, name = o.name}
        end
      end
      if e.type == "underground-belt" and e.belt_to_ground_type == "input" then
        local n = e.underground_belt_neighbour
        if n and not inside(n) then
          r.outputs[#r.outputs + 1] = {kind = "underground", from = brief(e), exit = brief(n),
                                       direction = n.direction}
        end
      end
    else
      local into = nil
      for _, o in pairs(e.belt_neighbours.outputs or {}) do
        if inside(o) then into = o end
      end
      if not into and e.type == "underground-belt" and e.belt_to_ground_type == "input" then
        local n = e.underground_belt_neighbour
        if n and inside(n) then into = n end
      end
      if into and in_band(e) then
        seeds[e.unit_number] = e
        -- where it goes on inside the box (up to 8 belts): the plan's own tile may be further in
        local path, cur = {}, into
        for _ = 1, 8 do
          local nxt = nil
          for _, o in pairs(cur.belt_neighbours.outputs or {}) do
            if inside(o) then nxt = o end
          end
          if not nxt and cur.type == "underground-belt" and cur.belt_to_ground_type == "input" then
            local n = cur.underground_belt_neighbour
            if n and inside(n) then nxt = n end
          end
          if not nxt then break end
          path[#path + 1] = {x = nxt.position.x, y = nxt.position.y, name = nxt.name,
                             map = cur.type == "underground-belt" and "same" or lane_map(cur, nxt)}
          cur = nxt
        end
        local x = {at = brief(e), into = brief(into), map = lane_map(e, into),
                   lane_rate = lane_rate(e.name), path = path}
        r.belts.crossings[#r.belts.crossings + 1] = x
        watch_lanes(e, x)
      end
    end
  end
  for _, i in pairs(s.find_entities_filtered{area = area_box(band), type = "inserter", force = "player"}) do
    local pp, dp = i.pickup_position, i.drop_position
    local pt = i.pickup_target
    if inside(i) then
      if not in_box(pp, b) and pt and pt.valid then
        if IS_BELT[pt.type] then
          if in_band(pt) then
            seeds[pt.unit_number] = pt
            r.belts.picked[#r.belts.picked + 1] = {at = brief(pt), by = brief(i)}
          else
            r.unsupported[#r.unsupported + 1] = {kind = "picks_far_belt", inserter = brief(i)}
          end
        else
          local x = {kind = "chest", at = tile_at(pp), from = pt.name, by = brief(i)}
          r.sources[#r.sources + 1] = x
          item_watch[#item_watch + 1] = {inserter = i, source = pt, items = {}, into = x}
        end
      end
      if not in_box(dp, b) then
        r.outputs[#r.outputs + 1] = {kind = "drain", at = tile_at(dp), by = brief(i)}
      end
    elseif in_band(i) then
      if in_box(dp, b) then
        local x = {kind = "inserter", inserter = brief(i), source_at = tile_at(pp),
                   from = pt and pt.valid and pt.name or nil}
        r.sources[#r.sources + 1] = x
        item_watch[#item_watch + 1] = {inserter = i, source = pt and pt.valid and pt or nil,
                                       items = {}, into = x}
      elseif in_box(pp, b) then
        r.outputs[#r.outputs + 1] = {kind = "inserter", inserter = brief(i), at = tile_at(dp)}
      end
    end
  end
  -- the belts to rebuild: upstream of every seed, while within the band
  local run = {}
  local queue = {}
  for _, e in pairs(seeds) do queue[#queue + 1] = e end
  while #queue > 0 do
    local e = table.remove(queue)
    if e.valid and not run[e.unit_number] then
      run[e.unit_number] = e
      for _, p in pairs(e.belt_neighbours.inputs or {}) do
        if p.force.name == "player" and in_band(p) and not run[p.unit_number] then queue[#queue + 1] = p end
      end
      if e.type == "underground-belt" and e.belt_to_ground_type == "output" then
        local n = e.underground_belt_neighbour
        if n and in_band(n) and not run[n.unit_number] then queue[#queue + 1] = n end
      end
    end
  end
  for u, e in pairs(run) do
    r.belts.mirror[#r.belts.mirror + 1] = brief(e)
    local fed = false
    for _, p in pairs(e.belt_neighbours.inputs or {}) do
      if run[p.unit_number] then fed = true end
    end
    if e.type == "underground-belt" and e.belt_to_ground_type == "output" then
      local n = e.underground_belt_neighbour
      if n and run[n.unit_number] then fed = true end
    end
    if not fed then
      local hd = {at = brief(e), lane_rate = lane_rate(e.name), feed_belt = belt_of(e.name)}
      r.belts.heads[#r.belts.heads + 1] = hd
      watch_lanes(e, hd)
    end
  end
  -- pipes crossing the edge
  for _, e in pairs(s.find_entities_filtered{area = area_box(band), force = "player"}) do
    if e.valid and in_band(e) and not IS_BELT[e.type] and e.type ~= "inserter" then
      local okn, nb = pcall(function() return #e.fluidbox end)
      for k = 1, (okn and nb or 0) do
        for _, c in pairs(e.fluidbox.get_connections(k) or {}) do
          if c.owner and c.owner.valid and inside(c.owner) then
            if e.type == "pipe" or e.type == "pipe-to-ground" then
              local feed_at = tile_at(e.position)
              if e.type == "pipe-to-ground" then
                for _, pc in pairs(e.fluidbox.get_pipe_connections(k) or {}) do
                  if pc.connection_type == "normal" and pc.target_position then
                    feed_at = tile_at(pc.target_position)
                  end
                end
              end
              local x = {entity = brief(e), feed_at = feed_at, into = brief(c.owner)}
              r.fluids[#r.fluids + 1] = x
              fluid_watch[#fluid_watch + 1] = {entity = e, index = k, fluids = {}, into = x}
            else
              r.unsupported[#r.unsupported + 1] = {kind = "fluid", entity = brief(e)}
            end
          end
        end
      end
    end
  end
  local id = (storage.dev_io_next or 0) + 1
  storage.dev_io_next = id
  local every = 5
  storage.dev_io[id] = {id = id, static = r, lane_watch = lane_watch, item_watch = item_watch,
                        fluid_watch = fluid_watch, samples = 0, every = every, next_tick = game.tick,
                        end_tick = game.tick + math.floor(seconds * 60 + 0.5)}
  r.id, r.start_tick = id, game.tick
  local nh = 0
  for _ in pairs(run) do nh = nh + 1 end
  return {id = id, start_tick = game.tick, end_tick = storage.dev_io[id].end_tick, belts = nh,
          sources = #r.sources, fluids = #r.fluids, outputs = #r.outputs}
end

-- Entities of the paste's supply, on the player force (no build event: never placed_by_run).
local function feed_make(s, made, spec)
  local e = s.create_entity{name = spec.name, position = spec.position, force = "player",
                            direction = spec.direction, type = spec.type,
                            create_build_effect_smoke = false}
  if not e then error("could not create " .. spec.name .. " at " .. spec.position.x .. "," .. spec.position.y) end
  made[spec.name] = (made[spec.name] or 0) + 1
  return e
end

local function free_for(s, spec)
  return s.can_place_entity{name = spec.name, position = spec.position, direction = spec.direction,
                            force = "player"}
end

local function filled_chest(s, made, pos, items)
  local c = feed_make(s, made, {name = "infinity-chest", position = pos})
  local k = 0
  local names = {}
  for item in pairs(items or {}) do names[#names + 1] = item end
  table.sort(names)
  for _, item in ipairs(names) do
    if prototypes.item[item] and k < 10 then
      k = k + 1
      c.set_infinity_container_filter(k, {name = item, count = 100, mode = "exactly"})
    end
  end
  return c, k
end

local function drain_chest(s, made, pos)
  local c = feed_make(s, made, {name = "infinity-chest", position = pos})
  c.remove_unfiltered_items = true
  return c
end

local function has_items(t)
  for _ in pairs(t or {}) do return true end
  return false
end

-- A head of the rebuilt belts fed at full belt rate: `ext` belts upstream of it, a straight one
-- behind those, and per lane with items a side-load from that side (belt, loader-1x1 from an
-- infinity chest holding the lane's items), as dev_e2e_trunk feeds its trunk. ext grows until
-- every tile is free.
local function feed_head(s, made, hd, dx, dy)
  local d = DIR_VEC[hd.at.direction]
  if not d then return {ok = false, error = "direction"} end
  local ux, uy = d[1], d[2]
  local hx, hy = hd.at.x + dx, hd.at.y + dy
  local sides = {}
  local lanes = hd.lanes or {left = {}, right = {}}
  if has_items(lanes.left) then sides[#sides + 1] = {v = {uy, -ux}, items = lanes.left, lane = "left"} end
  if has_items(lanes.right) then sides[#sides + 1] = {v = {-uy, ux}, items = lanes.right, lane = "right"} end
  for ext = 1, 8 do
    local nx, ny = hx - ext * ux, hy - ext * uy
    local specs = {}
    for k = 1, ext + 1 do
      specs[#specs + 1] = {name = hd.feed_belt, position = {x = hx - k * ux, y = hy - k * uy},
                           direction = hd.at.direction}
    end
    for _, sd in ipairs(sides) do
      local vx, vy = sd.v[1], sd.v[2]
      local toward = vec_dir(-vx, -vy)
      specs[#specs + 1] = {name = hd.feed_belt, position = {x = nx + vx, y = ny + vy}, direction = toward}
      specs[#specs + 1] = {name = "loader-1x1", position = {x = nx + 2 * vx, y = ny + 2 * vy},
                           direction = toward, type = "output"}
      specs[#specs + 1] = {name = "infinity-chest", position = {x = nx + 3 * vx, y = ny + 3 * vy},
                           items = sd.items}
    end
    local free = true
    for _, sp in ipairs(specs) do
      if not free_for(s, sp) then free = false break end
    end
    if free then
      for _, sp in ipairs(specs) do
        if sp.name == "infinity-chest" then filled_chest(s, made, sp.position, sp.items)
        else feed_make(s, made, sp) end
      end
      local fed = {}
      for _, sd in ipairs(sides) do fed[#fed + 1] = sd.lane end
      return {ok = true, at = {x = hx, y = hy}, ext = ext, lanes_fed = fed}
    end
  end
  return {ok = false, error = "no_room", at = {x = hx, y = hy}}
end

-- {id (a finished dev_module_io), dx, dy}: the module's supply rebuilt at its paste moved dx, dy:
-- the outside belts (mirror) with every head fed at full belt rate on the lanes the original's
-- carry (feed_head), infinity chests where inside inserters pick from outside containers, outside
-- inserters into the box with an infinity chest behind them, infinity pipes where pipes cross
-- (at least 100 % of the fluid seen), and drains where the module's outputs leave the box
-- (loader-1x1 into a deleting infinity chest after a belt, a deleting infinity chest where an
-- inserter drops). Returns {made (by name), heads, failed}.
handlers.dev_paste_feed = function(args)
  local c = storage.dev_io and storage.dev_io[tonumber(args.id) or -1]
  local dx, dy = tonumber(args.dx), tonumber(args.dy)
  if not c or not dx or not dy then return {ok = false, error = "bad_args", detail = "id of a dev_module_io, dx, dy"} end
  if not c.result then return {ok = false, error = "pending"} end
  local r = c.result
  local s = game.surfaces["nauvis"]
  local made, failed, heads = {}, {}, {}
  local function try(what, fn)
    local ok, err = pcall(fn)
    if not ok then failed[#failed + 1] = {what = what, error = tostring(err)} end
  end
  local function at(p) return {x = p.x + dx, y = p.y + dy} end
  -- belts: plain and splitters first, then underground ends (they pair with what is there)
  local order = {}
  for _, m in ipairs(r.belts.mirror) do if m.type == nil then order[#order + 1] = m end end
  for _, m in ipairs(r.belts.mirror) do if m.type ~= nil then order[#order + 1] = m end end
  for _, m in ipairs(order) do
    try("belt " .. m.name, function()
      feed_make(s, made, {name = m.name, position = at(m), direction = m.direction, type = m.type})
    end)
  end
  for _, hd in ipairs(r.belts.heads) do
    local okh, res = pcall(feed_head, s, made, hd, dx, dy)
    if not okh then res = {ok = false, error = tostring(res)} end
    heads[#heads + 1] = res
    if not res.ok then failed[#failed + 1] = {what = "head", error = res.error, at = res.at} end
  end
  for _, src in ipairs(r.sources) do
    try("source " .. src.kind, function()
      if src.kind == "chest" then
        filled_chest(s, made, at(src.at), src.items)
      else
        local i = src.inserter
        feed_make(s, made, {name = i.name, position = at(i), direction = i.direction})
        filled_chest(s, made, at(src.source_at), src.items)
      end
    end)
  end
  for _, f in ipairs(r.fluids) do
    try("fluid", function()
      if not f.fluid then error("no fluid seen") end
      if f.entity.name ~= "pipe" then
        feed_make(s, made, {name = f.entity.name, position = at(f.entity), direction = f.entity.direction})
      end
      local p = feed_make(s, made, {name = "infinity-pipe", position = at(f.feed_at)})
      p.set_infinity_pipe_filter{name = f.fluid, percentage = 1, mode = "at-least"}
    end)
  end
  for _, o in ipairs(r.outputs) do
    try("output " .. o.kind, function()
      if o.kind == "belt" or o.kind == "underground" then
        local d = DIR_VEC[o.direction]
        local p = o.kind == "belt" and at(o.at) or at(o.exit)
        if o.kind == "underground" then
          feed_make(s, made, {name = o.exit.name, position = p, direction = o.direction, type = "output"})
          p = {x = p.x + d[1], y = p.y + d[2]}
        end
        feed_make(s, made, {name = "loader-1x1", position = p, direction = o.direction, type = "input"})
        drain_chest(s, made, {x = p.x + d[1], y = p.y + d[2]})
      elseif o.kind == "drain" then
        drain_chest(s, made, at(o.at))
      elseif o.kind == "inserter" then
        local i = o.inserter
        feed_make(s, made, {name = i.name, position = at(i), direction = i.direction})
        drain_chest(s, made, at(o.at))
      end
    end)
  end
  return {made = made, heads = heads, failed = failed, failed_count = #failed}
end

-- {x1, y1, x2, y2} (the paste): its electric poles kept to their own network (copper wires to
-- poles outside the box cut), and, unless the box holds its own producer (generator, solar
-- panel, energy interface), script power: a substation outside the box within wire reach of the
-- pole nearest the edge, an electric-energy-interface beside it. Returns {poles, cut, needed,
-- substation, network_ok (the substation on the pole's network)}.
handlers.dev_paste_power = function(args)
  local b = box_of(args)
  if not b then return {ok = false, error = "bad_args", detail = "x1 < x2, y1 < y2"} end
  local s = game.surfaces["nauvis"]
  local poles = s.find_entities_filtered{area = area_box(b), type = "electric-pole", force = "player"}
  local function isolate(p)
    local n = 0
    local con = p.get_wire_connector(defines.wire_connector_id.pole_copper, false)
    for _, c in pairs(con and con.connections or {}) do
      if not in_box(c.target.owner.position, b) then
        con.disconnect_from(c.target)
        n = n + 1
      end
    end
    return n
  end
  local cut = 0
  for _, p in pairs(poles) do cut = cut + isolate(p) end
  local out = {poles = #poles, cut = cut}
  if #poles == 0 then out.needed = false return out end
  if #s.find_entities_filtered{area = area_box(b), force = "player", limit = 1,
                               type = {"generator", "solar-panel", "burner-generator",
                                       "electric-energy-interface"}} > 0 then
    out.needed = false
    return out
  end
  out.needed = true
  local function edge_d(p)
    return math.min(p.position.x - b.x1, b.x2 - p.position.x, p.position.y - b.y1, b.y2 - p.position.y)
  end
  table.sort(poles, function(a, c) return edge_d(a) < edge_d(c) end)
  local subp = prototypes.entity["substation"]
  for _, p in ipairs(poles) do
    local reach = math.min(p.prototype.get_max_wire_distance(), subp.get_max_wire_distance())
    local cands = {}
    local px, py = math.floor(p.position.x + 0.5), math.floor(p.position.y + 0.5)
    local rr = math.floor(reach)
    for x = px - rr, px + rr do
      for y = py - rr, py + rr do
        local d = math.sqrt((x - p.position.x) ^ 2 + (y - p.position.y) ^ 2)
        -- the substation's 2x2 box wholly outside the module's box
        local outside = x + 1 <= b.x1 or x - 1 >= b.x2 or y + 1 <= b.y1 or y - 1 >= b.y2
        if d <= reach - 0.5 and outside then cands[#cands + 1] = {x = x, y = y, d = d} end
      end
    end
    table.sort(cands, function(a, c) return a.d < c.d end)
    for _, cp in ipairs(cands) do
      if s.can_place_entity{name = "substation", position = {cp.x, cp.y}, force = "player"} then
        for _, o in ipairs({{0, 2}, {2, 0}, {0, -2}, {-2, 0}, {2, 2}, {-2, 2}, {2, -2}, {-2, -2}}) do
          local ep = {cp.x + o[1], cp.y + o[2]}
          if s.can_place_entity{name = "electric-energy-interface", position = ep, force = "player"} then
            local sub = s.create_entity{name = "substation", position = {cp.x, cp.y}, force = "player",
                                        create_build_effect_smoke = false}
            if not s.can_place_entity{name = "electric-energy-interface", position = ep, force = "player"} then
              sub.destroy()
              break
            end
            local eei = s.create_entity{name = "electric-energy-interface", position = ep, force = "player",
                                        create_build_effect_smoke = false}
            eei.electric_buffer_size = 1e10
            eei.power_production = 1e9
            eei.power_usage = 0
            local sc = sub.get_wire_connector(defines.wire_connector_id.pole_copper, true)
            local pc = p.get_wire_connector(defines.wire_connector_id.pole_copper, true)
            for _, c in pairs(sc.connections or {}) do
              local o2 = c.target.owner.position
              if not in_box(o2, b) then sc.disconnect_from(c.target) end
            end
            sc.connect_to(pc, false)
            return {poles = #poles, cut = cut, needed = true,
                    substation = pos_of(sub.position), interface = pos_of(eei.position),
                    pole = pos_of(p.position),
                    network_ok = sub.electric_network_id ~= nil and sub.electric_network_id == p.electric_network_id}
          end
        end
      end
    end
  end
  out.ok = false
  out.error = "no_room_for_power"
  return out
end

-- {x, y, length, lanes = {north item?, south item?}, below? = 8}: the fake-Claude scenarios'
-- fixture on the player force (not built by the run, so never counted as placed_by_run): the
-- ground from x - 8 to x + length + 2 and y - 4 to y + below cleared (everything but characters)
-- and landfilled, and charted; a yellow belt along +x on row y from x to x + length - 1, both
-- lanes fed (fed_belt's side-loading, loaders from infinity chests on the player force) and
-- backed up at its end; script power: a substation at (x - 1, y + 4) with an
-- electric-energy-interface below it (two poles connect within the shorter one's wire reach:
-- a small pole up to 7.5 tiles away, e.g. a module's first pole at x + 4.5). Returns
-- {belt = {y, x1, x2}, substation, area}. clear_only = true: only clear and landfill that ground
-- (a test's teardown).
handlers.dev_e2e_trunk = function(args)
  local x, y, length = tonumber(args.x), tonumber(args.y), tonumber(args.length)
  if not (x and y and length) or length < 4 or length > 600 then
    return {ok = false, error = "bad_args", detail = "x, y, length 4..600"}
  end
  x, y = math.floor(x), math.floor(y)
  local below = tonumber(args.below) or 8
  local lanes = args.lanes or {}
  local s = game.surfaces["nauvis"]
  local x1, y1, x2, y2 = x - 8, y - 4, x + length + 2, y + below
  s.request_to_generate_chunks({(x1 + x2) / 2, (y1 + y2) / 2}, math.ceil((x2 - x1) / 64) + 1)
  s.force_generate_chunk_requests()
  for _, e in pairs(s.find_entities_filtered{area = {{x1, y1}, {x2, y2}}}) do
    if e.valid and e.type ~= "character" then e.destroy() end
  end
  local tiles = {}
  for tx = x1, x2 - 1 do
    for ty = y1, y2 - 1 do tiles[#tiles + 1] = {name = "landfill", position = {tx, ty}} end
  end
  s.set_tiles(tiles)
  if args.clear_only then return {cleared = {x1 = x1, y1 = y1, x2 = x2, y2 = y2}} end
  chart_box(s, x1 - 32, y1 - 32, x2 + 32, y2 + 32)
  local function mk(name, px, py, opts)
    opts = opts or {}
    local e = s.create_entity{name = name, position = {px, py}, force = "player",
                              direction = opts.direction or defines.direction.north,
                              type = opts.type, create_build_effect_smoke = false}
    if not e then error("could not create " .. name .. " at " .. px .. "," .. py) end
    return e
  end
  local E, S, N = defines.direction.east, defines.direction.south, defines.direction.north
  for bx = x, x + length - 1 do mk("transport-belt", bx + 0.5, y + 0.5, {direction = E}) end
  local fx = x + 1.5
  local function feed(item, side)
    local c = mk("infinity-chest", fx, y + 0.5 + 3 * side)
    c.set_infinity_container_filter(1, {name = item, count = 100, mode = "exactly"})
    mk("loader-1x1", fx, y + 0.5 + 2 * side, {direction = side < 0 and S or N, type = "output"})
    mk("transport-belt", fx, y + 0.5 + side, {direction = side < 0 and S or N})
  end
  if lanes[1] then feed(lanes[1], -1) end
  if lanes[2] then feed(lanes[2], 1) end
  local sub = mk("substation", x - 1, y + 4)
  local eei = mk("electric-energy-interface", x - 1, y + 7)
  eei.electric_buffer_size = 1e10
  eei.power_production = 1e9
  return {belt = {y = y + 0.5, x1 = x + 0.5, x2 = x + length - 0.5}, substation = pos_of(sub.position),
          area = {x1 = x1, y1 = y1, x2 = x2, y2 = y2}}
end

-- {msg}: writes to the server's factorio-current.log.
-- {}: the burner-iron objective, judged from the world (for the end-to-end run's checks).
-- Every burner mining drill of the player force: what it mines, whether it has fuel, and the
-- stone furnace at its drop position (fuelled?). `pairs` counts drills on iron ore, fuelled,
-- dropping into a fuelled stone furnace. Plus iron plates produced (per minute) over the last
-- ten minutes and the last minute, from the force's production statistics.
handlers.dev_iron_check = function(args)
  local s = game.surfaces["nauvis"]
  local force = game.forces["player"]
  local function fuelled(e)
    local inv = e.get_fuel_inventory()
    local b = e.burner
    return (inv and not inv.is_empty()) or (b and b.currently_burning ~= nil) or false
  end
  local drills, pairs_ok = {}, 0
  for _, d in pairs(s.find_entities_filtered{name = "burner-mining-drill", force = force}) do
    local target = d.mining_target
    local dp = d.drop_position
    local furnace = s.find_entities_filtered{type = "furnace", area = {{dp.x - 0.05, dp.y - 0.05}, {dp.x + 0.05, dp.y + 0.05}}}[1]
    local info = {position = pos_of(d.position), direction = DIR_NAMES[d.direction] or d.direction,
                  mines = target and target.valid and target.name or nil, fuelled = fuelled(d),
                  furnace = furnace and {name = furnace.name, position = pos_of(furnace.position),
                                         fuelled = fuelled(furnace),
                                         plates = furnace.get_item_count("iron-plate")} or nil}
    for k, v in pairs(defines.entity_status) do if v == d.status then info.status = k end end
    if info.mines == "iron-ore" and info.fuelled and furnace and furnace.name == "stone-furnace"
        and info.furnace.fuelled then
      pairs_ok = pairs_ok + 1
    end
    drills[#drills + 1] = info
  end
  local stats = force.get_item_production_statistics(s)
  local function rate(idx)
    return stats.get_flow_count{name = "iron-plate", category = "input", precision_index = idx}
  end
  return {drills = drills, pairs = pairs_ok,
          iron_plates_per_min_1m = rate(defines.flow_precision_index.one_minute),
          iron_plates_per_min_10m = rate(defines.flow_precision_index.ten_minutes),
          iron_plates_total = stats.get_input_count("iron-plate"),
          furnaces = #s.find_entities_filtered{name = "stone-furnace", force = force}}
end

------------------------------------------------------------------------------ perf benchmarks
-- Test tooling only (the perf plan): a synthetic late-game base on the test server, built in
-- batches. The world is laid out in cells of PERF_CELL x PERF_CELL tiles, nx across, from (x0, y0);
-- cell k (0-based) is at column k % nx, row k // nx. Each cell holds a realistic mix: a row of six
-- assembling machines (iron-gear-wheel) fed from chests by inserters, with output inserters into
-- chests and a belt, and a row of three electric mining drills and three steel furnaces likewise;
-- medium poles reaching the neighbouring cells (so the whole base is one electric network), and
-- every POWER_EVERY-th cell an electric-energy-interface. Free corridors between the rows let
-- the character walk. Trees, rocks and cliffs in a cell are removed and water filled first.

local PERF_CELL = 32
local PERF_POWER_EVERY = 25

local function perf_cell(surface, force, ox, oy, k, empty)
  local area = {{ox, oy}, {ox + PERF_CELL, oy + PERF_CELL}}
  for _, e in pairs(surface.find_entities_filtered{area = area,
                                                    type = {"tree", "simple-entity", "cliff", "fish"}}) do
    e.destroy()
  end
  local water = surface.find_tiles_filtered{area = area, collision_mask = {"water_tile"}}
  if #water > 0 then
    local tiles = {}
    for _, t in pairs(water) do tiles[#tiles + 1] = {name = "landfill", position = t.position} end
    surface.set_tiles(tiles)
  end
  if empty then return 0 end
  local n = 0
  local function put(name, x, y, dir, extra)
    local spec = {name = name, position = {ox + x, oy + y}, force = force,
                  direction = dir or defines.direction.north}
    for key, v in pairs(extra or {}) do spec[key] = v end
    local e = surface.create_entity(spec)
    if e then n = n + 1 end
    return e
  end
  local north, east, south = defines.direction.north, defines.direction.east,
                             defines.direction.south
  for row = 0, 1 do
    local top = 4 + row * 14          -- the machines' top tile row
    for x = 0, 29 do put("transport-belt", x + 0.5, top - 2.5, east) end
    for i = 0, 5 do
      local cx = 2.5 + 5 * i
      local chest = put("iron-chest", cx, top - 1.5)
      if chest and row == 0 then chest.insert{name = "iron-plate", count = 200} end
      put("inserter", cx, top - 0.5, north)
      if row == 0 then
        put("assembling-machine-2", cx, top + 1.5, nil, {recipe = "iron-gear-wheel"})
      elseif i % 2 == 0 then
        put("electric-mining-drill", cx, top + 1.5, south)
      else
        put("steel-furnace", cx - 0.5, top + 1)
      end
      put("inserter", cx, top + 3.5, north)
      put("wooden-chest", cx, top + 4.5)
      put("medium-electric-pole", cx + 3, top + 1.5)
    end
    put("medium-electric-pole", 30.5, top + 8.5 + row * 2)
  end
  if k % PERF_POWER_EVERY == 0 then
    local eei = put("electric-energy-interface", 31, 11)
    if eei then
      eei.electric_buffer_size = 1e10
      eei.power_production = 1e8
      eei.power_usage = 0
    end
  end
  return n
end

-- {x0, y0, nx, first, last, empty?}: build cells first..last (0-based); the cells listed in
-- `empty` are only cleared (an open plaza). Returns {built, cells}.
handlers.dev_perf_base = function(args)
  local surface, force = game.surfaces["nauvis"], game.forces["player"]
  local x0, y0, nx = tonumber(args.x0), tonumber(args.y0), tonumber(args.nx)
  local first, last = tonumber(args.first), tonumber(args.last)
  if not (x0 and y0 and nx and first and last) or nx < 1 or last < first then
    return {ok = false, error = "bad_args", detail = "x0, y0, nx, first <= last"}
  end
  local empty = {}
  for _, k in pairs(args.empty or {}) do empty[k] = true end
  local built = 0
  for k = first, last do
    local cx, cy = k % nx, math.floor(k / nx)
    local ox, oy = x0 + cx * PERF_CELL, y0 + cy * PERF_CELL
    local cx1, cy1 = math.floor(ox / CHUNK), math.floor(oy / CHUNK)
    for gx = cx1, math.floor((ox + PERF_CELL - 1) / CHUNK) do
      for gy = cy1, math.floor((oy + PERF_CELL - 1) / CHUNK) do
        if not surface.is_chunk_generated({gx, gy}) then
          surface.request_to_generate_chunks({gx * CHUNK + 16, gy * CHUNK + 16}, 0)
          surface.force_generate_chunk_requests()
        end
      end
    end
    built = built + perf_cell(surface, force, ox, oy, k, empty[k])
  end
  return {built = built, cells = last - first + 1}
end

-- {}: the player force's entities on nauvis by type, their total, and the chunks generated and
-- charted (the game's charting) there.
handlers.dev_perf_info = function(args)
  local s, f = game.surfaces["nauvis"], game.forces["player"]
  local by_type, total = {}, 0
  local xs, ys = {}, {}
  for _, e in pairs(s.find_entities_filtered{force = f}) do
    if e.type ~= "character" then
      by_type[e.type] = (by_type[e.type] or 0) + 1
      total = total + 1
      xs[#xs + 1], ys[#ys + 1] = e.position.x, e.position.y
    end
  end
  table.sort(xs)
  table.sort(ys)
  local median = nil
  if total > 0 then
    local m = math.floor(total / 2) + 1
    median = {x = xs[m], y = ys[m]}
  end
  local chunks, charted = 0, 0
  for c in s.get_chunks() do
    chunks = chunks + 1
    if f.is_chunk_charted(s, c) then charted = charted + 1 end
  end
  return {total = total, by_type = by_type, chunks = chunks, charted = charted, tick = game.tick,
          median = median, bbox = total > 0 and {x1 = xs[1], y1 = ys[1], x2 = xs[total],
                                                 y2 = ys[total]} or nil,
          speed = game.speed, paused = game.tick_paused}
end

handlers.dev_log = function(args)
  log("[dev_log] " .. tostring(args.msg))
  return {}
end

-- {robots? = 2, clear? = false, items? = {name = n}}: the test character wears power armour with a
-- personal roboport and a battery (charged), and holds `robots` construction robots and `items` in
-- its inventory (test set-up for the personal roboport; the robots build ghosts near it from the
-- inventory). `clear` removes the armour (and its grid) instead.
handlers.dev_personal_roboport = function(args)
  local c = need_test_character()
  local armor = c.get_inventory(defines.inventory.character_armor)
  armor.clear()
  if args.clear then return {cleared = true} end
  armor.insert{name = "power-armor", count = 1}
  local grid = armor[1].grid
  if not grid then return {ok = false, error = "no_grid", detail = "power-armor has no grid"} end
  local port = grid.put{name = "personal-roboport-equipment"}
  grid.put{name = "battery-equipment"}
  grid.put{name = "battery-equipment"}
  for _, eq in pairs(grid.equipment) do eq.energy = eq.max_energy end
  local inv = c.get_main_inventory()
  inv.insert{name = "construction-robot", count = args.robots or 2}
  for name, n in pairs(args.items or {}) do inv.insert{name = name, count = n} end
  return {roboport_equipment = port ~= nil, equipment = #grid.equipment}
end

-- {x, y, robots? = 4, items? = {name = n}, power? = true}: a roboport with construction robots in
-- it, a passive provider chest holding `items` beside it, and power for it (an electric energy
-- interface and a medium pole), all of the player force (test set-up for ghosts and robots; the
-- robots then build ghosts from the chest). Returns the unit numbers and the network id.
handlers.dev_roboport = function(args)
  local s = game.surfaces["nauvis"]
  local function make(name, px, py)
    return s.create_entity{name = name, position = {x = px, y = py}, force = "player"}
  end
  local port = make("roboport", args.x, args.y)
  if not port then return {ok = false, error = "cannot_place", detail = "roboport"} end
  local n_robots = args.robots or 4
  if n_robots > 0 then
    port.get_inventory(defines.inventory.roboport_robot).insert{name = "construction-robot",
                                                                count = n_robots}
  end
  local chest = make("passive-provider-chest", args.x + 4.5, args.y + 0.5)
  for name, n in pairs(args.items or {}) do chest.insert{name = name, count = n} end
  local out = {roboport = port.unit_number, chest = chest and chest.unit_number}
  if args.power ~= false then
    local pole = make("medium-electric-pole", args.x + 3.5, args.y - 2.5)
    local eei = make("electric-energy-interface", args.x + 6.5, args.y - 2.5)
    if eei then
      eei.power_production = 100000
      eei.electric_buffer_size = 100000000
      eei.energy = 100000000
      out.eei = eei.unit_number
    end
    out.pole = pole and pole.unit_number
  end
  local net = port.logistic_network
  out.network = net and net.network_id or nil
  return out
end

-- {x, y}: test tooling (item modules): the module rule of claude-autopilot's module_slots.lua
-- (the check for machines not built yet: ghosts, blueprints, plans) against the game's own
-- module inventory can_insert, for every module and every machine with module slots, with no
-- recipe and with each of a few recipes the machine takes. Machines are created at x, y and
-- destroyed again. Returns {checked, mismatches = [{machine, recipe?, module, game, rule}]}.
local module_rule_ok, module_rule_lib = pcall(require, "__claude-autopilot__.scripts.module_slots")
handlers.dev_module_rule = function(args)
  if not module_rule_ok then return {ok = false, error = "no_module_slots", detail = tostring(module_rule_lib)} end
  local ms = module_rule_lib
  local s = game.surfaces["nauvis"]
  local mods = {}
  for name, _ in pairs(prototypes.get_item_filtered{{filter = "type", type = "module"}}) do
    mods[#mods + 1] = name
  end
  table.sort(mods)
  local RECIPES = {"iron-gear-wheel", "transport-belt", "electronic-circuit", "plastic-bar",
                   "sulfuric-acid", "speed-module", "casting-iron", "superconductor",
                   "advanced-oil-processing", "iron-plate", "steel-plate"}
  local out = {checked = 0, mismatches = {}, machines = {}}
  local x = args.x or 150
  for _, t in ipairs(ms.TYPES) do
    for name, p in pairs(prototypes.get_entity_filtered{{filter = "type", type = t}}) do
      if ms.slots(p) > 0 and p.items_to_place_this and #p.items_to_place_this > 0 then
        local e = s.create_entity{name = name, position = {x = x, y = args.y or 150},
                                  force = "player"}
        if e then
          out.machines[#out.machines + 1] = name
          local tries = {false}
          if t == "assembling-machine" then
            for _, r in ipairs(RECIPES) do tries[#tries + 1] = r end
          end
          for _, r in ipairs(tries) do
            local set = true
            if r then
              set = pcall(function() e.set_recipe(r) end)
              local got = set and e.get_recipe()
              set = got ~= nil and got.name == r
            end
            if set then
              local inv = e.get_module_inventory()
              inv.clear()
              local rp = r and prototypes.recipe[r] or nil
              for _, m in ipairs(mods) do
                local g = inv.can_insert{name = m} == true
                local rule = ms.allowed(p, rp, m) == true
                out.checked = out.checked + 1
                if g ~= rule and #out.mismatches < 30 then
                  out.mismatches[#out.mismatches + 1] = {machine = name, recipe = r or nil,
                                                         module = m, game = g, rule = rule}
                end
              end
            end
          end
          e.destroy()
          x = x + 12
        end
      end
    end
  end
  return out
end

require("combat_dev")(handlers, test_character)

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
