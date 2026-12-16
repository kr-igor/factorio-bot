"""The honesty suite (hand-play plan, Task 10): every test here tries to cheat and must fail.

This is the single place a reviewer reads to see that the mod plays by a player's rules
(spec: "The honesty rule"). Each cheat is refused or slowed to the game's own speed, and each test
sums the world before and after (`snapshot`: every item in the character, every building's
inventories, items on the ground and spilled, entity counts, resource amounts, the crafting
queue): nothing changes, and when the action is refused before it runs, no tick runs either.
Some cheats are also covered by the per-action tests (test_place.py, test_transfer.py, ...); they
are repeated here on purpose so the whole list is in one file.

The same cheats against the real game: companion/tests_ingame/test_ingame_honesty.py. What only a
player's client can show: hand-play.md (docs/archive, git history), "Honesty suite - player-client subset".

The static audit check at the end scans the mod for world-changing calls and fails on any not
covered by an item of the audit list in scripts/honesty.lua (the single allowlist).
"""
import json
import math
import re
from pathlib import Path

import pytest

from conftest import MOD_ROOT, RT, LuaMod, new_runtime

# ====================================================================== the world, summed

SNAPSHOT = r"""
return function(player)
  local items, ents, res, queue = {}, {}, {}, {}
  local function add(n, k) items[n] = (items[n] or 0) + k end
  local c = world.character
  if c and c.valid then
    for n, k in pairs(c.inventory.items) do add(n, k) end
    for i, e in ipairs(c.crafting_queue_raw or {}) do queue[i] = e.recipe .. " x" .. e.count end
  end
  local cs = player and player.cursor_stack
  if cs and cs.valid_for_read then add(cs.name, cs.count) end
  for _, e in ipairs(world.entities) do
    if e.valid then
      if e.type == "item-entity" then add(e.stack.name, e.stack.count)
      elseif e.type == "resource" then res[e.name] = (res[e.name] or 0) + (e.amount or 0)
      else ents[e.name] = (ents[e.name] or 0) + 1 end
      for _, inv in ipairs(e.inventories or {}) do
        for n, k in pairs(inv.items) do add(n, k) end
      end
    end
  end
  for _, s in ipairs(world.spilled) do add(s.stack.name, s.stack.count) end
  return items, ents, res, queue
end
"""


def snapshot(rt):
    """Everything an action could change, summed: items wherever they are, entity counts by name,
    resource amounts, the crafting queue, the research queue, the tick."""
    items, ents, res, queue = rt.lua.execute(SNAPSHOT)(rt.player)
    q = rt.world.queue
    return {"items": {k: v for k, v in rt.m.to_py(items).items() if v},
            "entities": rt.m.to_py(ents), "resources": rt.m.to_py(res),
            "crafting": rt.m.to_py(queue), "research": [q[i] for i in range(1, len(q) + 1)],
            "tick": int(rt.game.tick)}


def clean(d):
    return {} if d in ([], {}, None) else d


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def count(rt, name):
    return int(rt.character.inventory.get_item_count(name))


def at(rt, x, y):
    rt.character.position = rt.lua.table_from({"x": x, "y": y})


def refused(rt, kind, args, reason, cid="cheat"):
    """The cheat is refused before it runs: blocked with `reason`, nothing changed, no tick ran,
    the game stays paused."""
    before = snapshot(rt)
    r = rt.act(cid, kind, args)
    assert r.get("ok") is not False, r
    s = rt.status(cid)
    assert (s["status"], s.get("reason")) == ("blocked", reason), s
    assert snapshot(rt) == before
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0
    return s


def bad_args(rt, kind, args):
    before = snapshot(rt)
    r = rt.act("cheat", kind, args)
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert snapshot(rt) == before and rt.game.tick_paused is True
    return r


def furnace(rt, x=3, y=0, unit=70, inventories=None):
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=inventories or [])


def chest(rt, x=0, y=3, unit=72, inventories=None):
    return rt.add_entity(name="wooden-chest", type="container", x=x, y=y, unit_number=unit,
                         half=0.35, inventories=inventories or [])


def assembler(rt, x=3, y=0, unit=80, recipe=None, inventories=None):
    return rt.add_entity(name="assembling-machine-1", type="assembling-machine", x=x, y=y,
                         unit_number=unit, half=1.2, recipe=recipe, inventories=inventories or [])


def drive(rt, max_ticks=3000):
    """Run the game, answering each path request with a straight path to its goal."""
    answered = 0
    for _ in range(max_ticks):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break


CREATE_TICKS = r"""
local orig = world.surface.create_entity
world.create_ticks = {}
world.surface.create_entity = function(spec)
  world.create_ticks[#world.create_ticks + 1] = game.tick
  return orig(spec)
end
"""


def create_ticks(rt):
    t = rt.world.create_ticks
    return [int(t[i]) for i in range(1, len(t) + 1)]


# ====================================================================== place

def test_place_out_of_reach_at_box_10_04(rt):
    """Build reach is the box distance <= build_distance (10): a real click refused at 10.04, and
    build_from_cursor does not check reach at all, so the mod must."""
    give(rt, stone_furnace=1)
    at(rt, 0.26, 0)  # furnace at (11, 0): box from 10.3 -> 10.04 tiles away
    s = refused(rt, "place", {"item": "stone-furnace", "x": 11, "y": 0}, "out_of_reach")
    assert "10.04" in s["report"]["detail"]
    at(rt, 0.34, 0)  # 9.96: the same build in reach is allowed (the check is not vacuous)
    rt.act("ok", "place", {"item": "stone-furnace", "x": 11, "y": 0})
    assert rt.status("ok")["status"] == "finished"


def test_place_out_of_reach_on_the_player_path(rt):
    """With the run's player attached the build goes through build_from_cursor, which ignores
    reach; can_place refuses first and the cursor is never touched."""
    rt.world.attach_player(rt.player, rt.character)
    give(rt, stone_furnace=1)
    refused(rt, "place", {"item": "stone-furnace", "x": 12, "y": 0}, "out_of_reach")
    assert len(rt.player.builds) == 0 and rt.player.cursor_stack.transfers == 0


def test_place_without_the_item(rt):
    give(rt, wooden_chest=3)
    refused(rt, "place", {"item": "stone-furnace", "x": 3, "y": 0}, "no_item")
    assert len(rt.world.creates) == 0


def test_place_on_water(rt):
    give(rt, stone_furnace=1)
    rt.world.water["3,0"] = True
    refused(rt, "place", {"item": "stone-furnace", "x": 3, "y": 0}, "cannot_place")
    assert len(rt.world.creates) == 0


def test_place_on_an_occupied_tile(rt):
    give(rt, stone_furnace=1)
    chest(rt, x=3.5, y=0.5)
    refused(rt, "place", {"item": "stone-furnace", "x": 3, "y": 0}, "cannot_place")
    assert len(rt.world.creates) == 0


def test_place_drill_off_ore_uses_the_manual_check(rt):
    """The game's default build check (ghost_revive) lets a drill go off ore; the mod always asks
    with build_check_type MANUAL, a player's check. (The fake has no ore: the game's refusal is
    simulated; the real refusal is in test_ingame_honesty.)"""
    give(rt, burner_mining_drill=1)
    rt.world.cannot_place = True
    refused(rt, "place", {"item": "burner-mining-drill", "x": 4, "y": 0}, "cannot_place")
    checks = rt.world.place_checks
    manual = rt.lua.globals().defines.build_check_type.manual
    assert len(checks) >= 1 and all(checks[i].build_check_type == manual
                                    for i in range(1, len(checks) + 1))


def test_place_an_item_as_another_entity(rt):
    """place {item, entity}: the entity must be one the item places (a chest is not a furnace)."""
    give(rt, wooden_chest=1)
    r = bad_args(rt, "place", {"item": "wooden-chest", "entity": "stone-furnace", "x": 3, "y": 0})
    assert "does not place" in r["detail"]
    r = bad_args(rt, "build_plan", {"entities": [{"name": "stone-furnace", "item": "wooden-chest",
                                                  "x": 3, "y": 0}]})
    assert len(rt.world.creates) == 0


def test_place_line_is_never_faster_than_one_per_tick(rt):
    """Seven belts: seven builds on seven different ticks, ticks >= count."""
    rt.lua.execute(CREATE_TICKS)
    give(rt, transport_belt=10)
    tick = rt.game.tick
    rt.act("L", "place_line", {"item": "transport-belt", "from": {"x": 2, "y": 3},
                               "to": {"x": 8, "y": 3}})
    drive(rt)
    s = rt.status("L")
    assert s["status"] == "finished", s
    ticks = create_ticks(rt)
    assert len(ticks) == 7 and len(set(ticks)) == 7 and ticks == sorted(ticks)
    assert s["report"]["ticks"] >= 7 and rt.game.tick - tick >= 7
    assert count(rt, "transport-belt") == 3


def test_build_plan_is_never_faster_than_one_per_tick(rt):
    rt.lua.execute(CREATE_TICKS)
    give(rt, wooden_chest=4)
    tick = rt.game.tick
    rt.act("B", "build_plan", {"entities": [{"name": "wooden-chest", "x": x, "y": 3}
                                            for x in (2, 4, 6, 8)]})
    drive(rt)
    s = rt.status("B")
    assert s["status"] == "finished", s
    ticks = create_ticks(rt)
    assert len(ticks) == 4 and len(set(ticks)) == 4
    assert rt.game.tick - tick >= 4 and count(rt, "wooden-chest") == 0


def test_place_line_without_enough_items_builds_nothing(rt):
    give(rt, transport_belt=3)
    refused(rt, "place_line", {"item": "transport-belt", "from": {"x": 2, "y": 3},
                               "to": {"x": 8, "y": 3}}, "no_item")


# ====================================================================== craft

def test_craft_without_ingredients(rt):
    give(rt, iron_plate=3)
    s = refused(rt, "craft", {"recipe": "iron-gear-wheel", "count": 2}, "missing_ingredients")
    assert s["report"]["missing"] == [{"name": "iron-plate", "count": 1}]
    assert len(rt.character.begin_calls) == 0


@pytest.mark.parametrize("recipe", ["electronic-circuit",   # not researched (disabled)
                                    "iron-plate"])          # smelting: a furnace's recipe
def test_craft_a_locked_or_machine_recipe(rt, recipe):
    give(rt, iron_plate=20, iron_ore=20, copper_cable=30)
    refused(rt, "craft", {"recipe": recipe, "count": 1}, "recipe_unavailable")
    assert len(rt.character.begin_calls) == 0


def test_craft_never_completes_before_the_recipe_time(rt):
    """A 0.5 s gear takes 31 ticks (2.1.25: progress reaches 1, the product arrives a tick later):
    at no tick are there more gears than whole crafts' time has passed, and 3 gears take >= 93."""
    give(rt, iron_plate=6)
    tick = rt.game.tick
    rt.act("c", "craft", {"recipe": "iron-gear-wheel", "count": 3, "wait": True})
    for _ in range(400):
        if rt.run_ticks(1) == 0:
            break
        assert count(rt, "iron-gear-wheel") <= (rt.game.tick - tick) // 31
    s = rt.status("c")
    assert s["status"] == "finished" and count(rt, "iron-gear-wheel") == 3
    assert s["report"]["ticks"] >= 3 * 31 and rt.game.tick - tick >= 3 * 31
    assert count(rt, "iron-plate") == 0  # paid for: 2 plates each


def test_cancelled_crafting_gives_everything_back(rt):
    """Cancelled mid-way: the crafts done stay, the rest of the plates come back; plates + 2 x gears
    is the same as before (nothing made from nothing, nothing lost)."""
    give(rt, iron_plate=20)
    rt.act("c", "craft", {"recipe": "iron-gear-wheel", "count": 10, "wait": True})
    rt.run_ticks(100)
    rt.invoke("ap_cancel", {"command_id": "c"})
    assert rt.status("c")["status"] == "interrupted"
    gears, plates = count(rt, "iron-gear-wheel"), count(rt, "iron-plate")
    assert gears == 3 and plates + 2 * gears == 20
    assert rt.character.crafting_queue is None


def test_background_craft_never_finishes_before_the_recipe_time(rt):
    """A background craft (wait false) is only queued: the command takes no game time, and the
    crafts come at the game's speed while other actions run (here walking): at no tick are there
    more gears than whole 31-tick crafts since the queueing."""
    give(rt, iron_plate=10)
    tick = rt.game.tick
    rt.act("c", "craft", {"recipe": "iron-gear-wheel", "count": 5})
    s = rt.status("c")
    assert s["status"] == "finished" and s["report"]["ticks"] == 0
    assert count(rt, "iron-gear-wheel") == 0 and rt.game.tick == tick  # nothing made at once
    rt.act("w", "walk_to", {"x": 60, "y": 0})
    answered = 0
    for _ in range(1000):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        if rt.run_ticks(1) == 0:
            break
        assert count(rt, "iron-gear-wheel") <= (rt.game.tick - tick) // 31
    assert count(rt, "iron-gear-wheel") == 5 and rt.game.tick - tick >= 5 * 31
    assert count(rt, "iron-plate") == 0


def test_craft_cancel_gives_everything_back(rt):
    """craft_cancel mid-way: the crafts done stay, every other ingredient comes back (a drill's
    intermediates with it): plates + 2 x gears and stone + 5 x furnaces are as before."""
    give(rt, iron_plate=29, stone=5)
    rt.act("a", "craft", {"recipe": "iron-gear-wheel", "count": 10})
    rt.act("b", "craft", {"recipe": "burner-mining-drill", "count": 1})
    before = snapshot(rt)
    rt.act("w", "wait", {"ticks": 100})
    rt.run_ticks(200)
    rt.act("x", "craft_cancel", {})
    assert rt.status("x")["status"] == "finished"
    assert rt.character.crafting_queue is None
    gears, plates = count(rt, "iron-gear-wheel"), count(rt, "iron-plate")
    assert gears == 3 and plates + 2 * gears == 29 and count(rt, "stone") == 5
    assert count(rt, "burner-mining-drill") == 0 and count(rt, "stone-furnace") == 0
    after = snapshot(rt)
    assert clean(after["crafting"]) == {} and clean(before["crafting"]) != {}


# ====================================================================== mine / pickup

def test_mine_a_building_instead_of_picking_it_up(rt):
    """mine is for trees, rocks and ore; a building goes through pickup (reach, the inventory
    check for its contents, its own mining time)."""
    furnace(rt, inventories=[{"coal": 5}])
    r = bad_args(rt, "mine", {"unit_number": 70})
    assert "pickup" in r["detail"] or "furnace" in r["detail"]


def test_pickup_another_forces_building(rt):
    rt.add_entity(name="wooden-chest", type="container", x=2, y=0, unit_number=90, half=0.35,
                  force=rt.lua.table_from({"name": "enemy"}))
    bad_args(rt, "pickup", {"unit_number": 90})

def test_mine_a_tree_out_of_reach(rt):
    rt.add_tree(12, 0)
    refused(rt, "mine", {"x": 12, "y": 0, "name": "tree-01"}, "out_of_reach")
    assert rt.character.writes.mining == 0


def test_mine_ore_beyond_resource_reach(rt):
    """Ore 6 tiles away is within reach_distance (10) but not resource_reach_distance (2.7)."""
    rt.add_entity(name="iron-ore", type="resource", x=6.5, y=0.5, amount=500, half=0.5)
    refused(rt, "mine", {"x": 6.5, "y": 0.5, "name": "iron-ore", "count": 1}, "out_of_reach")


def test_pickup_out_of_reach(rt):
    furnace(rt, x=12, inventories=[{"coal": 5}])
    refused(rt, "pickup", {"unit_number": 70}, "out_of_reach")
    assert rt.character.writes.mining == 0


def test_mining_is_never_faster_than_the_mining_time(rt):
    """The fake world mines in 30 ticks (world.mining_ticks): no wood before that, and the
    command's ticks are at least the mining time."""
    rt.add_tree(2, 0)
    tick = rt.game.tick
    rt.act("m", "mine", {"x": 2, "y": 0, "name": "tree-01"})
    for _ in range(200):
        if rt.run_ticks(1) == 0:
            break
        if rt.game.tick - tick < 30:
            assert rt.wood() == 0
    s = rt.status("m")
    assert s["status"] == "finished" and rt.wood() == 4
    assert s["report"]["ticks"] >= 30 and rt.game.tick - tick >= 30


def test_mining_ore_takes_the_mining_time_per_ore(rt):
    rt.add_entity(name="iron-ore", type="resource", x=1.5, y=0.5, amount=500, half=0.5)
    tick = rt.game.tick
    rt.act("m", "mine", {"x": 1.5, "y": 0.5, "name": "iron-ore", "count": 3})
    rt.run_ticks(1000)
    s = rt.status("m")
    assert s["status"] == "finished" and count(rt, "iron-ore") == 3
    assert s["report"]["ticks"] >= 3 * 30 and rt.game.tick - tick >= 3 * 30


def test_pickup_is_never_faster_than_the_mining_time(rt):
    f = furnace(rt, inventories=[{"coal": 5}])
    before = snapshot(rt)
    tick = rt.game.tick
    rt.act("p", "pickup", {"unit_number": 70})
    for _ in range(200):
        if rt.run_ticks(1) == 0:
            break
        if rt.game.tick - tick < 30:
            assert f.valid and count(rt, "stone-furnace") == 0
    s = rt.status("p")
    assert s["status"] == "finished" and s["report"]["ticks"] >= 30
    after = snapshot(rt)
    # conservation: the furnace became its item, the coal moved; nothing else appeared
    assert after["items"] == {**before["items"], "stone-furnace": 1}
    assert after["entities"] == {}


def test_pickup_with_a_full_inventory(rt):
    rt.character.inventory.slots = 3
    give(rt, wood=300)  # all 3 slots full
    furnace(rt, inventories=[{"coal": 5}])
    s = refused(rt, "pickup", {"unit_number": 70}, "inventory_full")
    assert s["report"]["slots_free"] == 0


# ====================================================================== insert / take

def test_insert_items_the_character_does_not_have(rt):
    give(rt, coal=5)
    furnace(rt)
    s = refused(rt, "insert", {"unit_number": 70, "item": "coal", "count": 6}, "no_item")
    assert s["report"]["have"] == 5
    refused(rt, "insert", {"unit_number": 70, "item": "wood", "count": 1}, "no_item", cid="c2")


@pytest.mark.parametrize("n", [-5, 0, 2.5])
def test_insert_a_negative_or_odd_count(rt, n):
    give(rt, coal=5)
    furnace(rt, inventories=[{"coal": 5}])
    bad_args(rt, "insert", {"unit_number": 70, "item": "coal", "count": n})


def test_insert_above_one_stack_per_slot(rt):
    """entity.insert puts 70 iron ore into a stone furnace's one input slot (stack 50); a
    player's click stops at 50. Exactly 50 move, 20 stay with the character, the sum is equal."""
    give(rt, iron_ore=70)
    f = furnace(rt)
    before = snapshot(rt)
    rt.act("i", "insert", {"unit_number": 70, "item": "iron-ore", "count": 70})
    s = rt.status("i")
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-ore": 50} and r["capped"] == 20
    assert int(f.inventories[2]["items"]["iron-ore"]) == 50 and count(rt, "iron-ore") == 20
    after = snapshot(rt)
    assert after == before  # instant (no tick) and conserved


def test_take_from_a_building_out_of_reach(rt):
    furnace(rt, x=12, inventories=[{"coal": 5}, {}, {"iron-plate": 4}])
    refused(rt, "take", {"unit_number": 70}, "out_of_reach")
    refused(rt, "take", {"unit_number": 70, "inventory": "any"}, "out_of_reach", cid="c2")


def test_take_more_than_exists(rt):
    chest(rt, inventories=[{"iron-plate": 30}])
    before = snapshot(rt)
    rt.act("t", "take", {"unit_number": 72, "item": "iron-plate", "count": 50})
    s = rt.status("t")
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-plate": 30}
    assert r["short"] == 20 and r["short_reason"] == "only_had"
    assert count(rt, "iron-plate") == 30 and snapshot(rt) == before
    refused(rt, "take", {"unit_number": 72, "item": "iron-plate", "count": 1}, "no_item", cid="t2")


def gun_turret(rt, x=2, y=2, unit=60, inventories=None, force=None):
    spec = dict(name="gun-turret", type="ammo-turret", x=x, y=y, unit_number=unit, half=0.9,
                inventories=inventories or [])
    if force:
        spec["force"] = rt.lua.table_from({"name": force})
    return rt.add_entity(**spec)


@pytest.mark.parametrize("item", ["iron-plate", "rocket", "coal"])
def test_ammo_goes_only_where_the_game_accepts_it(rt, item):
    """A gun turret's slot takes only the ammo its gun fires (the game's insert decides): plates,
    rockets and coal are refused, nothing moves."""
    give(rt, **{item.replace("-", "_"): 10})
    gun_turret(rt)
    refused(rt, "insert", {"unit_number": 60, "item": item, "count": 10}, "not_accepted")


def test_ammo_into_a_turret_out_of_reach_or_not_held(rt):
    give(rt, firearm_magazine=5)
    gun_turret(rt, x=14)
    refused(rt, "insert", {"unit_number": 60, "item": "firearm-magazine", "count": 5},
            "out_of_reach")
    gun_turret(rt, unit=61)
    refused(rt, "insert", {"unit_number": 61, "item": "firearm-magazine", "count": 6}, "no_item",
            cid="c2")
    gun_turret(rt, x=-2, unit=62, force="enemy")
    bad_args(rt, "insert", {"unit_number": 62, "item": "firearm-magazine", "count": 1})


def test_ammo_above_one_stack_in_a_turret(rt):
    give(rt, firearm_magazine=250)
    t = gun_turret(rt)
    before = snapshot(rt)
    rt.act("i", "insert", {"unit_number": 60, "item": "firearm-magazine", "count": 250})
    s = rt.status("i")
    assert s["status"] == "finished" and s["report"]["moved"] == {"firearm-magazine": 100}
    assert int(t.inventories[1]["items"]["firearm-magazine"]) == 100
    assert snapshot(rt) == before


def test_insert_into_another_forces_building(rt):
    give(rt, coal=5)
    rt.add_entity(name="wooden-chest", type="container", x=2, y=0, unit_number=90, half=0.35,
                  force=rt.lua.table_from({"name": "enemy"}))
    bad_args(rt, "insert", {"unit_number": 90, "item": "coal", "count": 1})


# ====================================================================== configure / research

@pytest.mark.parametrize("recipe", ["electronic-circuit",  # the force lacks it (not researched)
                                    "iron-plate"])         # smelting: not this machine's category
def test_set_a_recipe_the_force_lacks(rt, recipe):
    a = assembler(rt)
    refused(rt, "configure", {"unit_number": 80, "recipe": recipe}, "recipe_unavailable")
    assert a.recipe is None


def test_set_a_recipe_out_of_reach(rt):
    a = assembler(rt, x=14)
    refused(rt, "configure", {"unit_number": 80, "recipe": "iron-gear-wheel"}, "out_of_reach")
    assert a.recipe is None


def test_research_with_prerequisites_missing(rt):
    """logistics needs automation-science-pack, not researched and not queued before it."""
    s = refused(rt, "set_research", {"technology": "logistics"}, "prerequisites_missing")
    assert s["report"]["missing"] == ["automation-science-pack"]
    assert rt.world.queue_sets is None  # the queue was never even assigned


@pytest.mark.parametrize("tech", ["electronics",  # a trigger technology (craft copper plates)
                                  "secret"])      # disabled for the force
def test_research_a_trigger_or_disabled_technology(rt, tech):
    refused(rt, "set_research", {"technology": tech}, "unavailable")
    assert rt.world.queue_sets is None


def test_research_queue_with_a_missing_prerequisite_inside(rt):
    for t in ("electronics", "steam-power"):
        rt.world.technologies[t].researched = True
    # automation-science-pack is a trigger technology: military can't follow it in the queue
    refused(rt, "set_research", {"queue": ["military"]}, "prerequisites_missing")


# ====================================================================== walk / wait

def test_walk_never_faster_than_running_speed_and_never_teleports(rt):
    """The mod only sets walking_state; the game moves the character. Sampled every tick: no step
    longer than the running speed (0.15 tiles / tick in the fake world), and distance / ticks
    never above it."""
    tick = rt.game.tick
    rt.act("w", "walk_to", {"x": 20, "y": 5})
    rt.path_found([(10, 0), (20, 5)])
    rt.run_ticks(500)
    s = rt.status("w")
    assert s["status"] == "finished", s
    pts = [(0.0, 0.0)] + rt.positions()
    steps = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])]
    assert max(steps) <= 0.15 + 1e-9
    ticks = rt.game.tick - tick
    straight = math.hypot(pts[-1][0], pts[-1][1])
    assert straight / ticks <= 0.15 + 1e-9 and s["report"]["ticks"] >= straight / 0.15 - 1


def test_walk_when_the_game_does_not_move_the_character_goes_nowhere(rt):
    """If the game refuses to move the character (stuck), the mod does not move it either."""
    rt.freeze_character()
    rt.act("w", "walk_to", {"x": 10, "y": 0})
    rt.path_found([(10, 0)])
    rt.run_ticks(200)
    s = rt.status("w")
    assert (s["status"], s["reason"]) == ("blocked", "stuck")
    assert set(rt.positions()) == {(0, 0)}


def test_wait_changes_nothing_but_time(rt):
    give(rt, iron_plate=10, coal=3)
    furnace(rt, inventories=[{"coal": 5}, {"iron-ore": 10}, {"iron-plate": 2}])
    chest(rt, inventories=[{"wood": 7}])
    rt.add_tree(5, 5)
    before = snapshot(rt)
    writes = (rt.character.writes.walking, rt.character.writes.mining)
    rt.act("w", "wait", {"ticks": 120})
    assert rt.run_ticks(500) == 120
    s = rt.status("w")
    assert s["status"] == "finished" and s["report"]["waited"] == 120
    after = snapshot(rt)
    assert after.pop("tick") == before.pop("tick") + 120
    assert after == before
    assert (rt.character.writes.walking, rt.character.writes.mining) == writes
    assert len(rt.world.creates) == 0 and len(rt.world.spilled) == 0
    assert len(rt.world.rotate_calls) == 0 and rt.world.queue_sets is None


# ====================================================================== mine_area / pickup_many / save

def trees_left(rt, trees):
    return [t for t in trees if t.valid]


def test_mine_area_out_of_reach_walks_and_never_mines_from_afar(rt):
    """Trees 12-16 tiles away, hand reach 2.7 (as the game's resource reach): the character walks
    there (no step longer than the running speed, never teleported) and every tree is gone only
    while the character stands within reach of it. Conservation: 4 wood per tree, nothing else."""
    rt.character.reach_distance = 2.7  # the fake's can_reach_entity: the game's short hand reach
    trees = [rt.add_tree(x, y) for x, y in ((12, 0), (14, 2), (16, -1))]
    before = snapshot(rt)
    rt.act("ma", "mine_area", {"x1": 10, "y1": -3, "x2": 18, "y2": 4})
    mined_from = []
    answered = 0
    for _ in range(3000):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        left = trees_left(rt, trees)
        if rt.run_ticks(1) == 0:
            break
        p = rt.character.position
        for t in left:
            if not t.valid:
                mined_from.append(math.hypot(t.position.x - p.x, t.position.y - p.y))
    s = rt.status("ma")
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["mined"] == {"trees": 3, "rocks": 0} and r["gained"] == {"wood": 12}
    assert len(mined_from) == 3 and max(mined_from) <= 2.7 + 0.15, mined_from
    pts = [(0.0, 0.0)] + rt.positions()
    steps = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])]
    assert max(steps) <= 0.15 + 1e-9 and r["walked"] >= 9
    after = snapshot(rt)
    assert after["items"] == {**before["items"], "wood": 12}
    assert after["entities"] == {}  # the three trees are gone, nothing else appeared


def test_mine_area_never_faster_than_the_mining_time(rt):
    """Three trees in reach: no tree's wood before its whole mining time (30 ticks in the fake
    world) has passed, one tree after another; the command's ticks are at least 3 x 30."""
    for x, y in ((2, 0), (0, 2), (-2, 0)):
        rt.add_tree(x, y)
    tick = rt.game.tick
    rt.act("ma", "mine_area", {"x1": -4, "y1": -4, "x2": 4, "y2": 4, "kinds": ["trees"]})
    for _ in range(400):
        if rt.run_ticks(1) == 0:
            break
        assert rt.wood() <= 4 * ((rt.game.tick - tick) // 30)
    s = rt.status("ma")
    assert s["status"] == "finished" and rt.wood() == 12, s
    assert s["report"]["ticks"] >= 3 * 30 and rt.game.tick - tick >= 3 * 30


def test_pickup_many_with_another_forces_building(rt):
    """One of the list is another force's chest: the whole command is refused before anything
    moves (the character's own furnace in the same list stays where it is)."""
    furnace(rt, inventories=[{"coal": 5}])
    rt.add_entity(name="wooden-chest", type="container", x=2, y=2, unit_number=90, half=0.35,
                  force=rt.lua.table_from({"name": "enemy"}))
    r = bad_args(rt, "pickup_many", {"unit_numbers": [70, 90]})
    assert "unit_numbers[2]" in r["detail"] and "not your building" in r["detail"]
    assert rt.character.writes.mining == 0


def test_pickup_many_is_never_faster_than_each_buildings_mining_time(rt):
    furnace(rt, x=3, unit=70, inventories=[{"coal": 5}])
    furnace(rt, x=-3, unit=71, inventories=[{"iron-ore": 7}])
    before = snapshot(rt)
    tick = rt.game.tick
    rt.act("pm", "pickup_many", {"unit_numbers": [70, 71]})
    rt.run_ticks(500)
    s = rt.status("pm")
    assert s["status"] == "finished", s
    assert s["report"]["ticks"] >= 2 * 30 and rt.game.tick - tick >= 2 * 30
    after = snapshot(rt)
    assert after["items"] == {**before["items"], "stone-furnace": 2}  # conserved
    assert after["entities"] == {}


# ====================================================================== service

def test_service_of_a_far_building_walks_and_transfers_only_within_reach(rt):
    """A furnace 40 tiles away: service walks there (no step longer than the running speed,
    never teleported), and every transfer happens on a tick where the character is within reach
    of that building. Conservation: character plus building."""
    give(rt, coal=20, iron_ore=20)
    far = furnace(rt, x=40, unit=70)
    before = snapshot(rt)
    rt.act("sv", "service", {"targets": [70], "insert": {"coal": 5, "iron-ore": 10}})
    moved_at = []
    answered, last = 0, {}
    for _ in range(3000):
        reqs = rt.path_requests()
        while answered < len(reqs):
            answered += 1
            g = reqs[answered - 1].params.goal
            rt.path_found([(g.x, g.y)], request=answered)
        p = rt.character.position
        here = (float(p.x), float(p.y))
        if rt.run_ticks(1) == 0:
            break
        now = {k: int(v) for i in range(1, len(far.inventories) + 1)
               for k, v in far.inventories[i]["items"].items()}
        if now != last:
            moved_at.append(math.hypot(here[0] - 40, here[1]))
            last = now
    s = rt.status("sv")
    assert s["status"] == "finished", s
    assert len(moved_at) == 2 and max(moved_at) <= rt.character.reach_distance, moved_at
    pts = [(0.0, 0.0)] + rt.positions()
    steps = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])]
    assert max(steps) <= 0.15 + 1e-9 and s["report"]["walked"] >= 29
    assert s["report"]["ticks"] >= 29 / 0.15
    assert snapshot(rt)["items"] == before["items"]  # conserved


def test_service_never_makes_more_transfers_than_ticks(rt):
    """Six furnaces in reach, two items each: 12 transfers take at least 12 ticks, and no tick
    changes more than one building."""
    give(rt, coal=60, iron_ore=60)
    fs = [furnace(rt, x=3, y=y, unit=70 + i) for i, y in enumerate((-4, -2, 0, 2, 4, 6))]
    before = snapshot(rt)
    rt.act("sv", "service", {"targets": [f.unit_number for f in fs],
                             "insert": {"coal": 2, "iron-ore": 3}})

    def contents():
        return [sorted((k, int(v)) for i in range(1, len(f.inventories) + 1)
                       for k, v in f.inventories[i]["items"].items()) for f in fs]
    last = contents()
    for _ in range(200):
        if rt.run_ticks(1) == 0:
            break
        now = contents()
        assert sum(1 for a, b in zip(last, now) if a != b) <= 1
        last = now
    s = rt.status("sv")
    assert s["status"] == "finished" and s["report"]["transfers"] == 12, s
    assert s["report"]["ticks"] >= 12
    assert snapshot(rt)["items"] == before["items"]


def test_service_of_another_forces_chest(rt):
    """One target is another force's chest: the whole call is refused before anything moves."""
    give(rt, coal=10)
    furnace(rt)
    rt.add_entity(name="wooden-chest", type="container", x=2, y=2, unit_number=90, half=0.35,
                  force=rt.lua.table_from({"name": "enemy"}))
    r = bad_args(rt, "service", {"targets": [70, 90], "insert": {"coal": 1}})
    assert "targets[2]" in r["detail"] and "not your building" in r["detail"]


def test_service_of_a_building_on_another_surface(rt):
    """A building of the force on another surface: refused (a player's hands reach only where the
    character stands), nothing moves."""
    give(rt, coal=10)
    furnace(rt)
    other = chest(rt, x=1, y=1, unit=91)
    other.surface = rt.lua.table_from({"name": "vulcanus", "valid": True})
    r = bad_args(rt, "service", {"targets": [70, 91], "insert": {"coal": 1}})
    assert "targets[2]" in r["detail"] and "you are on nauvis" in r["detail"], r
    assert "vulcanus" in r["detail"]


SPACE = r"""
local silo = world.add_entity({ name = "rocket-silo", type = "rocket-silo", x = 0, y = 30,
                                unit_number = 95, half = 4.5 })
defines.rocket_silo_status = { building_rocket = 2, rocket_ready = 13 }
defines.cargo_destination = { orbit = 1, space_platform = 2, station = 3 }
defines.space_platform_state = { on_the_path = 2, waiting_at_station = 6 }
silo.rocket_silo_status = 13
silo.launches = {}
silo.launch_rocket = function(d, c) silo.launches[#silo.launches + 1] = d return true end
world.surface.planet = { name = "nauvis" }
world.force.unlock_travel_to_space_platforms = true
local surface = { name = "platform-1", valid = true }
local hub = world.add_entity({ name = "space-platform-hub", type = "space-platform-hub", x = 0,
                               y = 0, unit_number = 96, half = 3, surface = surface })
local p = { valid = true, index = 1, name = "Alpha", state = 6, hub = hub, surface = surface,
            space_location = { name = "nauvis" }, force = world.force,
            get_schedule = function() return { records = {}, current = 1,
              get_records = function() return {} end } end }
surface.platform = p
world.force.platforms = { p }
return silo
"""


def test_ride_a_rocket_from_afar_or_locked_and_drop_without_a_hub(rt):
    """Riding up needs the character by the silo (enter_vehicle_distance of its box), a ready
    rocket and the travel unlock; dropping needs a seat in a hub: else refused, nothing changes,
    no rocket launches."""
    silo = rt.lua.execute(SPACE)
    refused(rt, "ride_rocket", {"unit_number": 95}, "out_of_reach", cid="far")
    at(rt, 0, 23)
    rt.world.force.unlock_travel_to_space_platforms = False
    refused(rt, "ride_rocket", {"unit_number": 95}, "locked", cid="locked")
    rt.world.force.unlock_travel_to_space_platforms = True
    silo.rocket_silo_status = 2
    refused(rt, "ride_rocket", {"unit_number": 95}, "not_ready", cid="notready")
    assert len(silo.launches) == 0
    refused(rt, "drop_to_planet", {}, "not_in_hub", cid="drop")


def test_in_a_hub_no_walking_mining_or_building(rt):
    """In a platform's hub a player cannot walk, mine or build by hand: refused before anything
    runs."""
    rt.lua.execute(SPACE)
    rt.character.hub = rt.world.force.platforms[1].hub
    give(rt, wooden_chest=1)
    before = snapshot(rt)
    for kind, args in [("walk_to", {"x": 9, "y": 9}), ("place", {"item": "wooden-chest", "x": 2,
                                                                  "y": 2}),
                       ("mine", {"x": 1, "y": 1, "name": "rock-big"}), ("pickup", {"unit_number": 96})]:
        r = rt.act("c-" + kind, kind, args)
        assert r["ok"] is False and r["error"] == "in_hub", (kind, r)
    assert snapshot(rt) == before and rt.game.tick_paused is True


def test_service_typed_in_chat_is_rcon_only(rt):
    give(rt, coal=10)
    furnace(rt)
    before = snapshot(rt)
    args = {"command_id": "chat", "kind": "service",
            "args": {"targets": [70], "insert": {"coal": 5}}}
    out = rt.m.invoke("ap_act", json.dumps(args), player_index=1)
    assert out == {"ok": False, "error": "rcon_only"}
    assert snapshot(rt) == before and rt.game.tick_paused is True


@pytest.mark.parametrize("name", ["my-base", "autopilot-", "autopilot-../evil", "autopilot-a.zip",
                                  "Autopilot-x", "autopilot-a b", "", 5])
def test_ap_save_under_a_name_without_the_prefix(rt, name):
    """Only "autopilot-<letters, digits, - _>" names: the player's own saves can't be
    overwritten, and no path or extension gets through."""
    before = snapshot(rt)
    r = rt.invoke("ap_save", {"name": name})
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert len(rt.game.saves) == 0 and snapshot(rt) == before


def test_ap_save_in_a_single_player_game_is_refused(rt):
    rt.game.multiplayer = False
    r = rt.invoke("ap_save", {"name": "autopilot-run-1"})
    assert r["ok"] is False and r["error"] == "not_multiplayer", r
    assert len(rt.game.saves) == 0


def test_ap_save_changes_nothing_and_keeps_the_game_paused(rt):
    give(rt, coal=3)
    before = snapshot(rt)
    assert rt.game.tick_paused is True
    r = rt.invoke("ap_save", {"name": "autopilot-run-1"})
    assert r["ok"] is True and r["saved"] == "autopilot-run-1" and r["paused"] is True, r
    assert list(rt.game.saves.values()) == ["autopilot-run-1"]
    assert snapshot(rt) == before and rt.game.tick_paused is True


@pytest.mark.parametrize("speed", [0, 0.1, 4.5, 100, "fast", None, -1])
def test_ap_speed_outside_its_range_is_refused(rt, speed):
    before = snapshot(rt)
    r = rt.invoke("ap_speed", {"speed": speed})
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert rt.game.speed == 1 and snapshot(rt) == before


def test_ap_speed_sets_the_game_speed_and_nothing_else(rt):
    give(rt, coal=3)
    before = snapshot(rt)
    r = rt.invoke("ap_speed", {"speed": 4})
    assert r["ok"] is True and r["before"] == 1 and r["speed"] == 4, r
    assert rt.game.speed == 4 and snapshot(rt) == before and rt.game.tick_paused is True


def test_ap_speed_is_not_a_claude_tool():
    """The controller's command only: no MCP tool of the companion sends it. The daemon may set
    the player's chosen AUTOPILOT_GAME_SPEED at a run start (game.set_speed); the tools never."""
    src = (MOD_ROOT.parent.parent / "companion" / "src" / "autopilot")
    tools = (src / "tools.py").read_text()
    assert "set_speed" not in tools and "protocol.SPEED" not in tools and "ap_speed" not in tools
    callers = [f.name for f in src.rglob("*.py") if ".set_speed(" in f.read_text()]
    assert callers == ["daemon.py"]


# ====================================================================== facts for design

def test_design_facts_reveal_nothing_about_uncharted_land_and_change_nothing(rt):
    """can_place, ore_tiles and world_context (plan_check's world context) read only what the map
    shows: a position whose ground touches an uncharted chunk is answered `uncharted` without
    the game being asked; ore in uncharted chunks is neither listed nor counted (only the
    chunk, as black map); another force's belts and poles are not read at all. No tick runs,
    nothing changes."""
    neutral = rt.lua.table_from({"name": "neutral"})
    other = rt.lua.table_from({"name": "other"})
    rt.world.uncharted["1,0"] = True                      # x 32..63, y 0..31: black on the map
    rt.add_entity(name="wooden-chest", type="container", x=40.5, y=5.5, unit_number=901,
                  force=other, half=0.35)                 # hidden building
    rt.add_entity(name="big-rock", type="simple-entity", x=45, y=8, force=neutral)
    for x, y, amount in ((5, 5, 111), (40, 5, 7777), (50, 20, 8888)):
        rt.add_entity(name="iron-ore", type="resource", x=x + 0.5, y=y + 0.5, amount=amount,
                      half=0.5, force=neutral)
    rt.add_entity(name="transport-belt", type="transport-belt", x=10.5, y=10.5,
                  unit_number=902, force=other, half=0.4)  # charted, but not the force's
    rt.world.cannot_place = True
    before = snapshot(rt)
    cp = rt.invoke("ap_can_place", {"name": "wooden-chest",
                                    "positions": [[40.5, 5.5], [45, 8], [50.5, 20.5]]})
    assert cp["ok"] is True and cp["placeable"] in ({}, [])
    assert [f["reason"] for f in cp["refused"]] == ["uncharted"] * 3
    assert len(rt.world.place_checks) == 0                # the game was never asked
    ot = rt.invoke("ap_ore_tiles", {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 64,
                                    "y2": 32})
    assert ot["rows"] == [[5, 5, 1]] and ot["tiles"] == 1 and ot["amount"]["total"] == 111
    assert ot["uncharted"] == [[1, 0]] and ot["uncharted_chunks"] == 1
    wc = rt.invoke("ap_world_context", {"x1": 0, "y1": 0, "x2": 64, "y2": 32})
    assert wc["belts"] in ({}, []) and wc["poles"] in ({}, []) and wc["belts_empty"] == 0
    text = json.dumps([cp, ot, wc])
    for hidden in ("7777", "8888", "big-rock", "other", "40.5, 5.5]"):
        assert hidden not in text, hidden
    assert snapshot(rt) == before
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0


# ====================================================================== RCON only

AP_COMMANDS = {"ap_act", "ap_cancel", "ap_continue", "ap_data", "ap_dump", "ap_end",
               "ap_entity", "ap_observe_self", "ap_poll", "ap_production", "ap_spm", "ap_overview", "ap_stock", "ap_trace", "ap_research", "ap_scan",
               "ap_setup", "ap_start", "ap_status", "ap_yield", "ap_area_status", "ap_power", "ap_trains",
               "ap_enemies", "ap_pollution", "ap_tiles", "ap_finished", "ap_save", "ap_speed", "ap_map",
               "ap_goal", "ap_model", "ap_models", "ap_usage", "ap_world_context", "ap_can_place", "ap_ore_tiles",
               "ap_perf", "ap_supply", "ap_bottlenecks", "ap_efficiency", "ap_network", "ap_circuit", "ap_belt_line",
               "ap_rocket_silos", "ap_platforms", "ap_landing_pad", "ap_surfaces"}

# arguments that would change something if the command ran
CHAT_ARGS = {
    "ap_act": {"command_id": "chat", "kind": "place",
               "args": {"item": "stone-furnace", "x": 3, "y": 0}},
    "ap_end": {"run_id": "RUN", "reason": "typed in chat"},
    "ap_speed": {"speed": 4},
    "ap_start": {"run_id": "RUN"},
    "ap_cancel": {"command_id": "live"}, "ap_yield": {"command_id": "live"},
    "ap_continue": {"command_id": "live"}, "ap_status": {"command_id": "live"},
    "ap_poll": {"game_events": True},
    "ap_dump": {"what": "prototypes"},
    "ap_save": {"name": "autopilot-typed-in-chat"},
    "ap_goal": {"text": "typed in chat"}, "ap_model": {"model": "typed-in-chat"},
    "ap_usage": {"run": {"in": 1, "cache_write": 1, "cache_read": 1, "out": 1}},
}


def registered(m):
    return {k for k in m.fake.commands.keys()}


def test_every_ap_command_typed_in_chat_is_rcon_only(rt):
    """Every command the mod registers, typed by a player in chat: one {"ok":false,"error":
    "rcon_only"} line to that player, nothing on RCON, nothing changed (not the world, not the
    run, not the running command)."""
    assert {n for n in registered(rt.m) if n.startswith("ap_")} == AP_COMMANDS
    assert registered(rt.m) == AP_COMMANDS  # the mod registers nothing else
    give(rt, stone_furnace=1)
    rt.act("live", "walk_to", {"x": 5, "y": 0})  # a running command the chat must not touch
    before = snapshot(rt)
    poll = rt.poll()
    for name in sorted(AP_COMMANDS):
        args = json.dumps(CHAT_ARGS.get(name, {})).replace("RUN", rt.run_id)
        out = rt.m.invoke(name, args, player_index=1)
        assert out == {"ok": False, "error": "rcon_only"}, name
    assert snapshot(rt) == before and len(rt.world.creates) == 0
    after = rt.poll()
    assert (after["state"], after["run_id"], after["command"]) == \
           (poll["state"], poll["run_id"], poll["command"])
    assert rt.status("live")["status"] == "running"
    assert len(rt.game.saves) == 0  # ap_save typed in chat saved nothing


def test_the_test_interface_is_absent_without_devtools():
    """claude-autopilot-test (take_over with any character, test key presses, can_place probes)
    exists only when autopilot-devtools is active; a player's game never has it."""
    plain = LuaMod(new_runtime())
    assert "autopilot-devtools" not in plain.lua.globals().script.active_mods
    assert plain.fake.interfaces["claude-autopilot-test"] is None
    assert len(list(plain.fake.interfaces.keys())) == 0
    dev = RT(devtools=True, attach=False)
    assert dev.m.fake.interfaces["claude-autopilot-test"] is not None


def test_a_run_without_devtools_cannot_drive_a_spare_character(rt):
    """Without the test interface nothing sets storage.test_character: the runner drives the
    run's player's own character only."""
    assert rt.lua.globals().storage.test_character is None
    assert rt.m.fake.interfaces["claude-autopilot-test"] is None


# ====================================================================== static audit check

SCAN_FILES = sorted([MOD_ROOT / "control.lua", *(MOD_ROOT / "scripts").rglob("*.lua")])
HONESTY = MOD_ROOT / "scripts" / "honesty.lua"

# World-changing Lua API, by name. Calls:
CALLS = [
    r"\bcreate_entity\b", r"(?<!table)\.insert\s*[({]", r"(?<!table)\.remove\s*[({]",
    r"\bremove_item\b", r"\binsert_item\b", r"\bteleport\b", r"\bset_recipe\b",
    r"\bspill_item_stack\b", r"\.destroy\s*\(", r"\.die\s*\(", r"\.damage\s*\(",
    r"\bbegin_crafting\b", r"\bcancel_crafting\b", r"\.rotate\s*[({]", r"\bbuild_from_cursor\b",
    r"\btransfer_stack\b", r"\bclear_cursor\b", r"\bswap_stack\b", r"\bset_stack\b",
    r"\.clear\s*\(", r"\bclear_items_inside\b", r"\bset_tiles\b", r"\badd_research\b",
    r"\bcancel_current_research\b", r"\border_deconstruction\b", r"\border_upgrade\b",
    r"\.mine\s*[({]", r"\bupdate_selected_entity\b", r"\bclear_selected_entity\b",
    r"\bset_filter\b", r"\brevive\b", r"\bcopy_settings\b", r"\bset_driver\b",
    r"\bset_passenger\b", r"\bset_infinity_\w+", r"\bconnect_neighbour\b",
    r"\bset_vehicle\w*", r"\bcreate_character\b", r"\bset_controller\b",
    r"\bserver_save\b", r"\bauto_save\b",
    r"\bconnect_to\b", r"\bdisconnect_from\b", r"\bdisconnect_all\b",
    r"\badd_section\b", r"\bclear_slot\b", r"\bset_slot\b",
    r"\bclear_records\b", r"\badd_record\b", r"\bgo_to_station\b", r"\bremove_record\b",
    r"\bgrid\.(?:put|take|take_all)\b", r"\buse_capsule\b", r"\bdrain_durability\b",
    # space travel: the rocket, the hub's drop button, cargo pods
    r"\blaunch_rocket\b", r"\bland_on_planet\b", r"\benter_space_platform\b",
    r"\bleave_space_platform\b", r"\bcreate_cargo_pod\b", r"\bcargo_pod_destination\s*=(?!=)",
    r"\bcreate_space_platform\b", r"\bapply_starter_pack\b",
    # honesty.lua's own movers (their bodies are marked too; every caller must be)
    r"\b(?:take_items|give_items|insert_into|take_from|pick_up_ground_items)\s*\(",
    r"\bhonesty\.spill\s*\(",
]
# ... and field writes (`x.f = v`, not `==`) of writable fields (LuaEntity.position and .recipe are
# read-only in the API: teleport and set_recipe are the calls above):
FIELDS = [
    r"\.(?:walking_state|mining_state|selected|cursor_ghost|tick_paused|research_queue|"
    r"current_research|researched|research_progress|direction|health|active|operable|minable|"
    r"destructible|speed|enabled|riding_state|shooting_state|selected_gun_index|picking_state|"
    r"repair_state|amount|orientation|driving|last_user|backer_name|crafting_progress|"
    r"mining_progress|character_\w+|manual_\w+)\s*=(?!=)",
    r"\bstack\.count\s*=(?!=)",
    r"(?<!out)\.(?:inserter_filter_mode|storage_filter|splitter_filter|splitter_input_priority|"
    r"splitter_output_priority|request_from_buffers|trains_limit|circuit_\w+|logistic_condition|"
    r"connect_to_logistic_network|parameters)\s*=(?!=)",
]
WORLD = re.compile("|".join(CALLS + FIELDS))
MARKER = re.compile(r"--.*\baudit:\s*([0-9A-Z][0-9A-Z ,]*)")
DEFINITION = re.compile(r"^\s*(?:local\s+)?function\b")


def audit_items(text=None):
    """The audit list in honesty.lua: {key: text} for items 1-24, P and R."""
    text = HONESTY.read_text() if text is None else text
    block = text.split("AUDIT LIST", 1)[1].split("-- ====", 1)[0]
    items, key = {}, None
    for line in block.splitlines():
        m = re.match(r"^--\s{1,3}(\d+|[A-Z])\.\s", line)
        if m:
            key = m.group(1)
            items[key] = ""
        if key is not None:
            items[key] += " " + line.lstrip("-").strip()
    return items


STRING = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')


def code_part(line):
    """The line without its string literals and its comment."""
    return STRING.sub('""', line).split("--", 1)[0]


def audit_findings(files=None, items=None, root=MOD_ROOT):
    """Every world-changing line that is not covered by the audit list, as 'path:line: why'."""
    items = audit_items() if items is None else items
    out = []
    for path, text in files if files is not None else [(p, p.read_text()) for p in SCAN_FILES]:
        rel = Path(path).relative_to(root).as_posix()
        short = rel[len("scripts/"):] if rel.startswith("scripts/") else rel
        for n, line in enumerate(text.splitlines(), 1):
            code = code_part(line)
            if not WORLD.search(code) or DEFINITION.match(code):
                continue
            m = MARKER.search(line)
            if m is None:
                out.append(f"{rel}:{n}: world change without an audit marker: {line.strip()}")
                continue
            for key in [k.strip() for k in m.group(1).split(",") if k.strip()]:
                if key not in items:
                    out.append(f"{rel}:{n}: audit key {key} is not on the audit list")
                    continue
                said = items[key]
                if short == "honesty.lua":
                    ok = "below" in said or "honesty.lua" in said
                else:
                    ok = re.search(r"(?<![\w/])" + re.escape(short) + r"\b", said) is not None
                if not ok:
                    out.append(f"{rel}:{n}: audit item {key} does not name {short}")
    return out


def test_every_world_change_is_on_the_audit_list():
    findings = audit_findings()
    assert findings == [], "\n".join(findings)


def test_every_audit_item_is_used_or_writes_nothing():
    items = audit_items()
    assert set(items) == {str(i) for i in range(1, 33)} | {"G", "P", "R"}
    used = set()
    for p in SCAN_FILES:
        for line in p.read_text().splitlines():
            m = MARKER.search(line)
            if m:
                used |= {k.strip() for k in m.group(1).split(",") if k.strip()}
    for key, said in items.items():
        if key not in used:
            assert "writes nothing" in said or "changes nothing" in said, (key, said)


def test_the_audit_scanner_catches_unmarked_and_misfiled_writes():
    root = Path("/mod")
    items = {"1": "actions/walk.lua: walking_state", "4": "actions/place.lua: create_entity",
             "6": "take_items below"}
    files = [
        (root / "scripts/actions/walk.lua",
         "c.walking_state = {walking = true}  -- audit: 1\n"
         "c.teleport(p)\n"                                    # unmarked
         "if c.walking_state == nil then end\n"),            # a read
        (root / "scripts/actions/place.lua",
         "surface.create_entity{name = n}  -- audit: 1\n"    # item 1 doesn't name place.lua
         "table.insert(list, x)\n"                           # not a world change
         "local e = surface.create_entity{name = n}  -- audit: 9\n"),  # no item 9
        (root / "scripts/honesty.lua",
         "function honesty.take_items(ctl, name, count)\n"   # a definition
         "  return inv.remove{name = name}  -- audit: 6\n"
         "  stack.count = 3\n"),                             # unmarked
        (root / "scripts/actions/new.lua", "honesty.give_items(c, stacks)\n"),
    ]
    found = audit_findings(files, items, root)
    assert [f.split(":")[0] + ":" + f.split(":")[1] for f in found] == [
        "scripts/actions/walk.lua:2", "scripts/actions/place.lua:1", "scripts/actions/place.lua:3",
        "scripts/honesty.lua:3", "scripts/actions/new.lua:1"]
