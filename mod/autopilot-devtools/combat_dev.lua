-- Test set-up for combat (autopilot-devtools only): enemies placed by the test, health set. Never
-- active in a player's run.
--
-- dev_enemy {name, positions = [{x, y}], attack? = false, active? = false}: enemy-force entities
--   (biters, spawners, worms). Spawners are disabled_by_script (they send nothing) unless
--   `active`; with `attack` a unit is commanded to attack the test character. Returns
--   {entities = [{unit_number, name, position}]}.
-- dev_enemy_clear {}: destroys every enemy dev_enemy made (they are kept in storage: the generic
--   dev_remove finds only the player force's entities by unit number), and the corpses enemies
--   left on nauvis (they fill the ground later tests look for clear areas on).
-- dev_health {health?}: the test character's health (default full); returns {health, max_health}.
-- dev_enemies_left {x1, y1, x2, y2}: enemy entities by name in the area (the game's count).

return function(handlers, test_character)
  local function need_character()
    local c = test_character()
    if not c then error("no test character (dev_character first)") end
    return c
  end

  handlers.dev_enemy = function(args)
    local surface = game.surfaces["nauvis"]
    local c = test_character()
    local out = {}
    for _, p in ipairs(args.positions or {}) do
      local e = surface.create_entity{name = args.name, position = {x = p.x, y = p.y},
                                      force = "enemy"}
      if not e then return {ok = false, error = "create_failed", detail = args.name} end
      if e.type == "unit-spawner" and not args.active then e.disabled_by_script = true end
      if args.attack and c and e.type == "unit" then
        e.commandable.set_command{type = defines.command.attack, target = c,
                                  distraction = defines.distraction.none}
      end
      storage.dev_enemies = storage.dev_enemies or {}
      storage.dev_enemies[#storage.dev_enemies + 1] = e
      out[#out + 1] = {unit_number = e.unit_number, name = e.name,
                       position = {x = e.position.x, y = e.position.y}}
    end
    return {entities = out}
  end

  handlers.dev_enemy_clear = function(args)
    local n = 0
    for _, e in ipairs(storage.dev_enemies or {}) do
      if e.valid then e.destroy() n = n + 1 end
    end
    storage.dev_enemies = {}
    local corpses = 0
    for _, e in pairs(game.surfaces["nauvis"].find_entities_filtered{type = "corpse"}) do
      local name = e.name
      if name:find("biter") or name:find("spitter") or name:find("worm") or name:find("spawner") then
        e.destroy()
        corpses = corpses + 1
      end
    end
    return {removed = n, corpses = corpses}
  end

  handlers.dev_combat_state = function(args)
    local c = need_character()
    local ammo = c.get_inventory(defines.inventory.character_ammo)
    local st = ammo[1]
    local ss = c.shooting_state
    return {shooting = {state = ss.state, position = ss.position},
            selected_gun_index = c.selected_gun_index, health = c.health,
            ammo = st.valid_for_read and {name = st.name, count = st.count, ammo = st.ammo} or nil,
            position = {x = c.position.x, y = c.position.y}}
  end

  handlers.dev_health = function(args)
    local c = need_character()
    local max = c.max_health or c.prototype.get_max_health()
    c.health = tonumber(args.health) or max
    return {health = c.health, max_health = max}
  end

  handlers.dev_enemies_left = function(args)
    local surface = game.surfaces["nauvis"]
    local out = {}
    for _, e in pairs(surface.find_entities_filtered{
        area = {{args.x1, args.y1}, {args.x2, args.y2}}, force = "enemy"}) do
      out[e.name] = (out[e.name] or 0) + 1
    end
    return {entities = out}
  end
end
