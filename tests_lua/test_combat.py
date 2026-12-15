"""combat: the enemies read, shoot, the automatic self-defence, attack_base, use_item, the armor
grid actions and the enemy_base_near alert, against the fake world (conftest.FAKE_WORLD) with a
small shooting model added here: a character that holds the shoot key at a position in range
hurts the enemy there (6 health per tick) and uses a round per tick (a magazine holds 10)."""
import json

import pytest

SHOOTING = r"""
local W = world
W.enemy = { name = "enemy" }
W.shoot_damage = 6
prototypes.item["submachine-gun"].attack_parameters.range = 18
prototypes.item["firearm-magazine"].magazine_size = 10
game.forces = { enemy = { get_evolution_factor = function() return W.evolution or 0.25 end } }
local c = W.character
c.health = 250
c.get_health_ratio = function() return c.health / 250 end
c.selected_gun_index = 1
local orig = W.step
W.step = function()
  orig()
  local ss = rawget(c, "shooting_state")
  -- the shoot-enemy key: the game aims at the enemy nearest the position (2.1.25), within range;
  -- no selection is needed (shooting_selected would need it: the model does not fire for it, so a
  -- shot that depends on the selection fails here)
  if ss and ss.state == defines.shooting.shooting_enemies and c.valid then
    local slot = c.get_inventory(defines.inventory.character_ammo)[c.selected_gun_index or 1]
    if slot.valid_for_read then
      local best, bd = nil, math.huge
      for _, e in ipairs(W.entities) do
        if e.valid and e.force == W.enemy then
          local dx, dy = e.position.x - ss.position.x, e.position.y - ss.position.y
          if dx * dx + dy * dy < bd then best, bd = e, dx * dx + dy * dy end
        end
      end
      if best ~= nil then
        local e = best
        do
          local d = math.sqrt((e.position.x - c.position.x) ^ 2 + (e.position.y - c.position.y) ^ 2)
          if d <= 18 + 1 then
            e.health = e.health - W.shoot_damage
            W.shots = (W.shots or 0) + 1
            slot.ammo = (slot.ammo or 10) - 1
            if slot.ammo <= 0 then
              slot.count = slot.count - 1
              slot.ammo = 10
              if slot.count <= 0 then slot.set_stack(nil) end
            end
            if e.health <= 0 then e.valid = false end
          end
        end
      end
    end
  end
end
"""


@pytest.fixture
def cb(rt):
    rt.lua.execute(SHOOTING)
    return rt


def arm(rt, mags=5):
    g = rt.character.get_inventory(4)
    g[1].set_stack(rt.lua.table_from({"name": "submachine-gun", "count": 1}))
    a = rt.character.get_inventory(5)
    a[1].set_stack(rt.lua.table_from({"name": "firearm-magazine", "count": mags}))
    a[1].ammo = 10


def enemy(rt, name, type_, x, y, health=15):
    e = rt.add_entity(name=name, type=type_, x=x, y=y, half=0.5, force=rt.world.enemy,
                      unit_number=None)
    rt.world.next_unit += 1
    e.unit_number = rt.world.next_unit
    e.health = health
    e.max_health = health
    return e


def ammo_left(rt):
    s = rt.character.get_inventory(5)[1]
    return int(s.count) if s.valid_for_read else 0


def hit(rt, cause):
    rt.m.fire("on_entity_damaged", entity=rt.character, final_damage_amount=5, cause=cause,
              force=rt.world.enemy)


def drive(rt, n, goal_path=True):
    """n ticks; every new path request is answered with the straight line to its goal."""
    answered = getattr(rt, "_answered", 0)
    for _ in range(n):
        if rt.run_ticks(1) == 0:
            break
        reqs = rt.path_requests()
        while answered < len(reqs):
            g = reqs[answered].params.goal
            rt.path_found([(g.x, g.y)], request=answered + 1)
            answered += 1
    rt._answered = answered


# ----------------------------------------------------------------------------- enemies read

def test_enemies_read_lists_and_groups_bases(cb):
    enemy(cb, "small-biter", "unit", 10, 0)
    enemy(cb, "biter-spawner", "unit-spawner", 30, 0, 350)
    enemy(cb, "biter-spawner", "unit-spawner", 40, 5, 350)
    enemy(cb, "medium-worm-turret", "turret", 35, 8, 400)
    enemy(cb, "biter-spawner", "unit-spawner", 200, 0, 350)       # another base, far
    r = cb.invoke("ap_enemies", {"radius": 256})
    assert r["units_total"] == 1 and r["spawners_total"] == 3 and r["worms_total"] == 1
    assert r["evolution"] == {"factor": 0.25, "unit_tier": "medium"}
    b = r["bases"]
    assert [x["spawners"] for x in b] == [2, 1] and b[0]["worms"] == 1
    assert b[0]["worm_names"] == {"medium-worm-turret": 1}
    assert b[0]["threat"]["score"] == pytest.approx(2 * (1 + 1.0) + 3, abs=0.2)
    assert b[0]["distance"] == pytest.approx(30, abs=0.2)
    assert r["nearest_base"] == b[0]
    assert r["units"][0]["kind"] == "unit" and r["spawners"][0]["health"] == 350


def test_enemies_read_is_around_a_point_and_only_what_is_seen(cb):
    enemy(cb, "biter-spawner", "unit-spawner", 300, 0, 350)       # charted: seen
    enemy(cb, "biter-spawner", "unit-spawner", 300, 100, 350)     # in an uncharted chunk, far
    cb.world.uncharted["9,3"] = True
    r = cb.invoke("ap_enemies", {"x": 300, "y": 50, "radius": 100})
    assert r["spawners_total"] == 1
    assert [s["position"] for s in r["spawners"]] == [{"x": 300, "y": 0}]
    near = enemy(cb, "small-worm-turret", "turret", 20, 0)         # uncharted but near: visible
    cb.world.uncharted["0,0"] = True
    r = cb.invoke("ap_enemies", {})
    assert r["worms_total"] == 1 and r["worms"][0]["unit_number"] == near.unit_number


# ----------------------------------------------------------------------------- shoot

def test_shoot_kills_a_biter_and_reports(cb):
    arm(cb)
    b = enemy(cb, "small-biter", "unit", 10, 0, 15)
    assert cb.act("s1", "shoot", {"unit_number": int(b.unit_number)})["ok"] is True
    cb.run_ticks(60)
    s = cb.status("s1")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["kills"] == 1 and r["target"]["alive"] is False
    assert r["ammo_used"] == 3                              # 15 health / 6 per round
    assert ammo_left(cb) == 5 and int(cb.character.get_inventory(5)[1].ammo) == 7
    assert cb.character.shooting_state.state == 0           # let go of the key at the end


def test_shoot_by_position_and_refusals(cb):
    b = enemy(cb, "small-biter", "unit", 10, 0)
    # no gun
    s = cb.act("s1", "shoot", {"unit_number": int(b.unit_number)})
    assert cb.status("s1")["reason"] == "no_gun"
    cb.character.get_inventory(4)[1].set_stack(cb.lua.table_from({"name": "submachine-gun", "count": 1}))
    cb.act("s2", "shoot", {"unit_number": int(b.unit_number)})
    assert cb.status("s2")["reason"] == "no_ammo"
    arm(cb)
    far = enemy(cb, "small-biter", "unit", 25, 0)
    cb.act("s3", "shoot", {"unit_number": int(far.unit_number)})
    s3 = cb.status("s3")
    assert s3["reason"] == "out_of_range" and s3["report"]["range"] == 18
    cb.act("s4", "shoot", {"x": 80, "y": 80})
    assert cb.status("s4")["reason"] == "no_target"
    own = cb.add_entity(name="stone-furnace", type="furnace", x=3, y=3, unit_number=900)
    cb.act("s5", "shoot", {"unit_number": 900})
    assert cb.status("s5")["reason"] == "not_enemy" and own.valid
    cb.act("s6", "shoot", {"x": 10.5, "y": 0.5})                 # the nearest enemy to a point
    cb.run_ticks(60)
    assert cb.status("s6")["status"] == "finished" and not b.valid


def test_shoot_times_out_and_stops_without_ammo(cb):
    arm(cb, 20)
    tough = enemy(cb, "big-worm-turret", "turret", 12, 0, 100000)
    cb.act("s1", "shoot", {"unit_number": int(tough.unit_number), "duration_s": 1})
    cb.run_ticks(120)
    s = cb.status("s1")
    assert s["status"] == "blocked" and s["reason"] == "timeout" and s["report"]["kills"] == 0
    assert s["report"]["target"]["alive"] is True
    cb.act("s2", "shoot", {"unit_number": int(tough.unit_number), "duration_s": 60})
    cb.run_ticks(400)
    s2 = cb.status("s2")
    assert s2["reason"] == "no_ammo" and s2["report"]["ammo_used"] + s["report"]["ammo_used"] == 200
    s = s2
    assert ammo_left(cb) == 0
    for bad in ({}, {"unit_number": 0}, {"x": 1}, {"unit_number": 5, "duration_s": 500}):
        r = cb.act("sb", "shoot", bad)
        assert r["ok"] is False, bad


# ----------------------------------------------------------------------------- self-defence

def test_a_walk_shoots_back_at_an_attacker(cb):
    arm(cb)
    cb.act("w1", "walk_to", {"x": 40, "y": 0})
    cb.path_found([(40, 0)])
    biter = enemy(cb, "small-biter", "unit", 6, 1, 15)
    cb.run_ticks(5)
    hit(cb, biter)
    assert cb.status("w1")["status"] == "running"            # an enemy hit does not interrupt
    cb.run_ticks(40)
    assert not biter.valid
    cb.run_ticks(400)
    s = cb.status("w1")
    assert s["status"] == "finished"
    assert s["report"]["defended"]["kills"] == 1 and s["report"]["defended"]["ammo_used"] == 3
    assert cb.character.shooting_state.state == 0


def test_without_a_gun_or_from_other_damage_the_command_is_interrupted(cb):
    cb.act("w1", "walk_to", {"x": 40, "y": 0})
    cb.path_found([(40, 0)])
    biter = enemy(cb, "small-biter", "unit", 6, 1)
    cb.run_ticks(3)
    hit(cb, biter)                                           # no gun to answer with
    assert cb.status("w1")["reason"] == "damaged"
    arm(cb)
    cb.act("w2", "walk_to", {"x": 40, "y": 0})
    cb.path_found([(40, 0)], request=1)
    cb.run_ticks(3)
    cb.damage_character()                                    # no enemy cause: as before
    assert cb.status("w2")["reason"] == "damaged"


def test_low_health_hands_the_command_back(cb):
    arm(cb)
    cb.act("w1", "walk_to", {"x": 40, "y": 0})
    cb.path_found([(40, 0)])
    biter = enemy(cb, "small-biter", "unit", 6, 1, 100000)
    cb.character.health = 50                                 # 20 %: under MIN_HEALTH_FRAC
    cb.run_ticks(3)
    hit(cb, biter)
    assert cb.status("w1")["reason"] == "damaged"


def test_between_commands_it_answers_and_reports_an_event(cb):
    arm(cb)
    cb.act("w1", "walk_to", {"x": 1, "y": 0})
    biter = enemy(cb, "small-biter", "unit", 5, 0, 15)
    cb.game.tick_paused = False
    hit(cb, biter)
    cb.run_ticks(30)
    assert not biter.valid
    cb.run_ticks(320)
    ev = [e for e in cb.invoke("ap_poll", {"game_events": True})["game_events"]
          if e["event"] == "defended"]
    assert ev and ev[0]["kills"] == 1 and ev[0]["ammo_used"] == 3


def test_a_worm_out_of_range_that_hits_does_not_keep_the_gun_off_the_biters(cb):
    # live run: a worm just out of range was the "nearest enemy" and the biters in range were
    # never shot
    arm(cb)
    cb.act("w1", "walk_to", {"x": -40, "y": 0})                # away from the worm
    cb.path_found([(-40, 0)])
    worm = enemy(cb, "small-worm-turret", "turret", 19.6, 0, 100000)
    biter = enemy(cb, "small-biter", "unit", 5, 3, 15)
    cb.run_ticks(2)
    hit(cb, worm)
    cb.run_ticks(30)
    assert not biter.valid and worm.health == 100000
    s = cb.status("w1")
    assert s["status"] == "running" or s["report"]["defended"]["kills"] == 1


def test_units_in_range_come_before_a_worm_in_range(cb):
    arm(cb)
    cb.act("w1", "wait", {"ticks": 600})
    worm = enemy(cb, "small-worm-turret", "turret", 5, 0, 100000)
    biter = enemy(cb, "small-biter", "unit", 12, 0, 15)
    cb.game.tick_paused = False
    hit(cb, worm)
    cb.run_ticks(30)
    assert not biter.valid and worm.health < 100000          # the biter first, then the worm


def test_a_biter_closing_in_is_shot_before_it_bites_between_commands(cb):
    arm(cb)
    cb.act("w1", "walk_to", {"x": 1, "y": 0})
    cb.game.tick_paused = False
    biter = enemy(cb, "small-biter", "unit", 12, 0, 15)
    spawner = enemy(cb, "biter-spawner", "unit-spawner", 10, 5, 350)
    cb.run_ticks(1)
    # the shoot-enemy key, aimed at the biter: no selection needed (a player's cursor owns it)
    ss = cb.character.shooting_state
    assert ss.state == 1 and ss.position.x == 12
    cb.run_ticks(39)                                         # no hit at all
    assert not biter.valid and spawner.health == 350         # a spawner is never a defence target
    assert cb.character.shooting_state.state == 0            # let go once it is dead
    cb.run_ticks(400)
    ev = [e for e in cb.invoke("ap_poll", {"game_events": True})["game_events"]
          if e["event"] == "defended"]
    assert ev and ev[0]["kills"] == 1


def test_a_walk_body_blocked_by_biters_is_not_stuck_while_the_gun_fires(cb):
    arm(cb)
    cb.act("w1", "walk_to", {"x": 40, "y": 0})
    cb.path_found([(40, 0)])
    biter = enemy(cb, "small-biter", "unit", 3, 0, 300)      # tough: takes ~50 ticks
    cb.freeze_character()
    hit(cb, biter)
    cb.run_ticks(65)
    assert cb.status("w1")["status"] == "running" and not biter.valid
    cb.world.frozen = False
    cb.run_ticks(400)
    assert cb.status("w1")["status"] == "finished"


# ----------------------------------------------------------------------------- attack_base

def small_base(rt):
    sp = enemy(rt, "biter-spawner", "unit-spawner", 50, 0, 30)
    w = enemy(rt, "small-worm-turret", "turret", 48, 6, 30)
    return sp, w


def test_attack_base_clears_a_small_base(cb):
    arm(cb, 20)
    sp, w = small_base(cb)
    assert cb.act("a1", "attack_base", {"x": 50, "y": 0})["ok"] is True
    drive(cb, 2000)
    s = cb.status("a1")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["cleared"] is True and r["kills"]["worms"] == 1 and r["kills"]["spawners"] == 1
    assert not sp.valid and not w.valid
    assert r["ammo_used"] == 10 and r["remaining"] == {"spawners": 0, "worms": 0}
    assert r["position"]["x"] > 25                           # it walked up to gun range
    assert cb.character.shooting_state.state == 0


COUNT_SELECTED = r"""
local c = world.character
local mt = getmetatable(c)
local old = mt.__newindex
world.selected_writes = 0
mt.__newindex = function(t, k, v)
  if k == "selected" then world.selected_writes = world.selected_writes + 1 end
  old(t, k, v)
end
local clear = c.clear_selected_entity
c.clear_selected_entity = function()
  world.selected_writes = world.selected_writes + 1
  clear()
end
"""


def test_shoot_and_attack_base_use_the_shoot_enemy_key_and_never_the_selection(cb):
    # a player attached owns the selection (its cursor): firing must not depend on it
    cb.lua.execute(COUNT_SELECTED)
    arm(cb, 20)
    b = enemy(cb, "small-biter", "unit", 10, 0, 30)
    cb.act("s1", "shoot", {"unit_number": b.unit_number})
    cb.run_ticks(1)
    ss = cb.character.shooting_state
    assert ss.state == 1 and ss.position.x == 10
    drive(cb, 20)
    assert cb.status("s1")["status"] == "finished" and not b.valid
    sp, w = small_base(cb)
    biter = enemy(cb, "small-biter", "unit", 6, 2, 30)          # near the character
    assert cb.act("a1", "attack_base", {"x": 50, "y": 0})["ok"] is True
    cb.run_ticks(1)
    assert cb.character.shooting_state.position.x == 6            # the biter first
    drive(cb, 2000)
    s = cb.status("a1")
    assert s["status"] == "finished" and s["report"]["kills"]["units"] == 1, s
    assert not sp.valid and not w.valid
    assert cb.world.selected_writes == 0


def test_attack_base_retreats_on_low_health(cb):
    arm(cb, 20)
    sp, w = small_base(cb)
    cb.act("a1", "attack_base", {"x": 50, "y": 0, "retreat_health": 0.5})
    drive(cb, 100)
    assert cb.status("a1")["status"] == "running"
    cb.character.health = 100                                # 40 %
    drive(cb, 600)
    s = cb.status("a1")
    assert s["status"] == "blocked" and s["reason"] == "retreated"
    assert s["report"]["retreat_reason"] == "health" and s["report"]["cleared"] is False
    assert s["report"]["position"]["x"] < 8                  # back near where it started
    assert any(e["event"] == "retreat" for e in s["events"])


def test_attack_base_refusals(cb):
    sp, w = small_base(cb)
    cb.act("a1", "attack_base", {"x": 50, "y": 0})
    assert cb.status("a1")["reason"] == "no_gun"
    arm(cb)
    cb.act("a2", "attack_base", {"x": 300, "y": 300})
    assert cb.status("a2")["reason"] == "no_base"
    assert cb.act("a3", "attack_base", {"x": 1})["ok"] is False
    assert cb.act("a4", "attack_base", {"x": 1, "y": 1, "retreat_health": 2})["ok"] is False


def test_attack_base_retreats_when_the_ammo_runs_out(cb):
    arm(cb, 1)
    enemy(cb, "biter-spawner", "unit-spawner", 50, 0, 100000)
    cb.act("a1", "attack_base", {"x": 50, "y": 0})
    drive(cb, 1500)
    s = cb.status("a1")
    assert s["reason"] == "retreated" and s["report"]["retreat_reason"] == "no_ammo"
    assert s["report"]["ammo_used"] == 10


# ----------------------------------------------------------------------------- use_item

def capsule_world(rt):
    rt.lua.execute("""
      prototypes.item["raw-fish"] = { name = "raw-fish", type = "capsule", stack_size = 100,
        capsule_action = { type = "use-on-self" } }
      prototypes.item["grenade"] = { name = "grenade", type = "capsule", stack_size = 100,
        capsule_action = { type = "throw", attack_parameters = { range = 20, cooldown = 30 } } }
      local c, inv = world.character, world.character.inventory
      local find = inv.find_item_stack
      inv.find_item_stack = function(n)
        local s = find(n)
        if s then
          s.use_capsule = function(who, pos)
            world.capsule_uses = (world.capsule_uses or {})
            world.capsule_uses[#world.capsule_uses + 1] = { n, pos.x, pos.y }
            if n == "raw-fish" then who.health = math.min(250, who.health + 80) end
            return true
          end
        end
        return s
      end
    """)


def test_use_item_heals_with_fish_and_throws_a_grenade(cb):
    capsule_world(cb)
    cb.character.inventory.insert(cb.lua.table_from({"name": "raw-fish", "count": 3}))
    cb.character.inventory.insert(cb.lua.table_from({"name": "grenade", "count": 2}))
    cb.character.health = 100
    cb.act("u1", "use_item", {"item": "raw-fish"})
    s = cb.status("u1")
    assert s["status"] == "finished" and s["report"]["health_before"] == 100
    assert s["report"]["health_after"] == 180 and s["report"]["count_left"] == 2
    cb.act("u2", "use_item", {"item": "grenade", "x": 10, "y": 0})
    assert cb.status("u2")["report"]["count_left"] == 1
    cb.act("u3", "use_item", {"item": "grenade", "x": 10, "y": 0})
    assert cb.status("u3")["reason"] == "cooldown"
    cb.game.tick = cb.game.tick + 60
    cb.act("u4", "use_item", {"item": "grenade", "x": 40, "y": 0})
    assert cb.status("u4")["reason"] == "out_of_range"
    assert cb.act("u5", "use_item", {"item": "grenade"})["ok"] is False
    cb.act("u6", "use_item", {"item": "stone-furnace"})
    assert cb.status("u6")["reason"] == "not_a_capsule" or cb.status("u6")["reason"] == "no_item"


# ----------------------------------------------------------------------------- the armor grid

GRID = r"""
  local items = {}
  local grid = { width = 4, height = 4, equipment = {} }
  local function shape(name) return name == "battery-equipment" and {width = 1, height = 2}
                              or {width = 1, height = 1} end
  prototypes.equipment = { ["solar-panel-equipment"] = { take_result = { name = "solar-panel-equipment" } },
                           ["battery-equipment"] = { take_result = { name = "battery-equipment" } } }
  for _, n in ipairs({"solar-panel-equipment", "battery-equipment"}) do
    prototypes.item[n] = { name = n, stack_size = 50, type = "item",
                           place_as_equipment_result = { name = n } }
  end
  grid.put = function(spec)
    local s = shape(spec.name)
    local function free(x, y)
      for _, e in ipairs(grid.equipment) do
        local es = e.shape
        if x < e.position.x + es.width and x + s.width > e.position.x and
           y < e.position.y + es.height and y + s.height > e.position.y then return false end
      end
      return x + s.width <= grid.width and y + s.height <= grid.height
    end
    local px, py = nil, nil
    if spec.position then
      if free(spec.position.x, spec.position.y) then px, py = spec.position.x, spec.position.y end
    else
      for y = 0, grid.height - 1 do for x = 0, grid.width - 1 do
        if px == nil and free(x, y) then px, py = x, y end
      end end
    end
    if px == nil then return nil end
    local e = { valid = true, name = spec.name, position = { x = px, y = py }, shape = s }
    grid.equipment[#grid.equipment + 1] = e
    return e
  end
  grid.take = function(spec)
    for i, e in ipairs(grid.equipment) do
      if e == spec.equipment then table.remove(grid.equipment, i); e.valid = false
        return { name = e.name, count = 1, quality = "normal" } end
    end
  end
  local armor = world.character.get_inventory(defines.inventory.character_armor)[1]
  armor.set_stack({ name = "heavy-armor", count = 1 })
  armor.grid = grid
  grid.max_shield, grid.shield = 0, 0
  world.grid = grid
"""


def test_grid_insert_and_remove_move_equipment_between_inventory_and_grid(rt):
    rt.lua.execute(GRID)
    rt.character.inventory.insert(rt.lua.table_from({"name": "solar-panel-equipment", "count": 2}))
    rt.character.inventory.insert(rt.lua.table_from({"name": "battery-equipment", "count": 1}))
    rt.act("g1", "grid_insert", {"equipment": "solar-panel-equipment"})
    s = rt.status("g1")
    assert s["status"] == "finished" and s["report"]["equipped"] == {
        "name": "solar-panel-equipment", "item": "solar-panel-equipment", "x": 0, "y": 0}
    assert s["report"]["grid"]["free_cells"] == 15
    rt.act("g2", "grid_insert", {"equipment": "battery-equipment", "x": 3, "y": 2})
    assert rt.status("g2")["status"] == "finished"
    rt.act("g3", "grid_insert", {"equipment": "solar-panel-equipment", "x": 3, "y": 3})
    assert rt.status("g3")["reason"] == "no_room"             # the battery stands there
    assert rt.character.inventory.get_item_count("solar-panel-equipment") == 1
    eq = rt.invoke("ap_observe_self")["equipment"]
    assert eq["grid"]["equipment"] == {"solar-panel-equipment": 1, "battery-equipment": 1}
    assert eq["grid"]["at"][0] == {"name": "solar-panel-equipment", "x": 0, "y": 0}
    rt.act("g4", "grid_remove", {"equipment": "battery-equipment"})
    assert rt.status("g4")["report"]["removed"]["x"] == 3
    assert rt.character.inventory.get_item_count("battery-equipment") == 1
    rt.act("g5", "grid_remove", {"equipment": "battery-equipment"})
    assert rt.status("g5")["reason"] == "not_found"
    rt.act("g6", "grid_insert", {"equipment": "iron-plate"})
    assert rt.status("g6")["reason"] in ("not_equipment",)
    assert rt.act("g7", "grid_insert", {"equipment": "battery-equipment", "x": 1})["ok"] is False


def test_grid_needs_armor_with_a_grid_and_the_item(rt):
    rt.lua.execute(GRID)
    rt.act("g1", "grid_insert", {"equipment": "solar-panel-equipment"})
    assert rt.status("g1")["reason"] == "no_item"
    rt.character.get_inventory(3)[1].set_stack(None)
    rt.character.inventory.insert(rt.lua.table_from({"name": "solar-panel-equipment", "count": 1}))
    rt.act("g2", "grid_insert", {"equipment": "solar-panel-equipment"})
    assert rt.status("g2")["reason"] == "no_grid"
    assert rt.character.inventory.get_item_count("solar-panel-equipment") == 1


# ----------------------------------------------------------------------------- enemy_base_near

def test_enemy_base_near_is_debounced_and_bounded(cb):
    lua = cb.lua
    bases = lua.eval("require('scripts.bases')")
    sp = enemy(cb, "biter-spawner", "unit-spawner", 40, 0, 350)
    far = enemy(cb, "biter-spawner", "unit-spawner", 900, 900, 350)
    cb.add_entity(name="stone-furnace", type="furnace", x=0, y=20, unit_number=901)
    d = lua.table_from({"spawners": lua.table_from({1: sp, 2: far})})
    events = lua.eval("{}")
    pushf = lua.eval("function(t) return function(e) t[#t + 1] = e end end")(events)

    def step(n):
        for _ in range(n):
            cb.game.tick += 1
            bases.check(d, cb.world.force, cb.world.surface, pushf)

    step(300)
    assert len(events) == 0                                   # the first check: not confirmed yet
    step(700)                                                 # a second check in a row: reported
    assert len(events) == 1
    e = events[1]
    assert e["event"] == "enemy_base_near" and e["count"] == 1
    assert e["bases"][1]["spawners"] == 1 and e["bases"][1]["nearest_building"]["name"] == "stone-furnace"
    step(2000)
    assert len(events) == 1                                   # not again until the reminder
    step(18000)
    assert len(events) == 2
    # bounded: a pass touches at most PER_TICK spawners a tick
    sps = [enemy(cb, "biter-spawner", "unit-spawner", 40 + i, 3, 350) for i in range(25)]
    d2 = lua.table_from({"spawners": lua.table_from({i + 1: s for i, s in enumerate(sps)})})
    queries = lua.eval("(function() local n = 0; local f = world.surface.find_entities_filtered; "
                       "world.surface.find_entities_filtered = function(x) n = n + 1; return f(x) end; "
                       "return function() local v = n; n = 0; return v end end)()")
    cb.game.tick += 600
    worst = 0
    for _ in range(10):
        cb.game.tick += 1
        bases.check(d2, cb.world.force, cb.world.surface, pushf)
        worst = max(worst, queries())
    assert 0 < worst <= 10
