"""ap_entity, ap_data and ap_production against the fake world: reads only, no tick, the reply
small."""
import json
import re

import pytest


def ok(r):
    assert r["ok"] is True, r
    return r


def bad(r, says=""):
    assert r["ok"] is False and r["error"] == "bad_args", r
    assert says in r["detail"], r
    return r


def unchanged(rt, fn):
    tick, paused = rt.game.tick, rt.game.tick_paused
    r = fn()
    assert rt.game.tick == tick and rt.game.tick_paused == paused
    return r


# ------------------------------------------------------------------ ap_entity

def test_entity_furnace_detail(rt):
    f = rt.add_entity(name="stone-furnace", type="furnace", x=3, y=0, unit_number=600,
                      status=1, inventories=[{"coal": 4}, {"iron-ore": 5}, {"iron-plate": 2}])
    f.crafting_progress = 0.25
    f.health, f.energy = 200, 90000
    f.get_recipe = rt.lua.eval("function() return {name = 'iron-plate'} end")
    f.burner = rt.lua.eval("""{currently_burning = {name = {name = 'coal'}, quality = 'normal'},
                               remaining_burning_fuel = 3357900}""")
    r = ok(unchanged(rt, lambda: rt.invoke("ap_entity", {"unit_number": 600})))
    assert r["name"] == "stone-furnace" and r["type"] == "furnace" and r["unit_number"] == 600
    assert r["position"] == {"x": 3, "y": 0} and r["distance"] == 3
    assert r["entity_status"] == "working" and r["recipe"] == "iron-plate"
    assert r["crafting_progress"] == 0.25 and r["health"] == 200
    assert r["burner"] == {"burning": "coal", "remaining_mj": 3.36}
    assert r["energy_kj"] == 90
    assert r["inventories"] == {"fuel": {"coal": 4}, "input": {"iron-ore": 5},
                                "output": {"iron-plate": 2}}
    assert "force" not in r
    assert len(json.dumps(r)) < 1000


def test_entity_drill_drop_position_and_by_position(rt):
    d = rt.add_entity(name="burner-mining-drill", type="mining-drill", x=24, y=24,
                      unit_number=601, status=59, direction=4)
    d.drop_position = rt.lua.table_from({"x": 25.296875, "y": 23.65234375})
    d.mining_progress = 0
    r = ok(rt.invoke("ap_entity", {"x": 24.2, "y": 24.1, "name": "burner-mining-drill"}))
    assert r["unit_number"] == 601 and r["direction"] == "east" and r["entity_status"] == "no_fuel"
    assert r["drop_position"] == {"x": 25.3, "y": 23.65}
    assert r["inventories"] == {}  # (lupa: an empty table) the fuel slot is empty


def test_entity_gun_turret_shows_its_ammo(rt):
    rt.add_entity(name="gun-turret", type="ammo-turret", x=2, y=2, unit_number=603, status=1,
                  inventories=[{"firearm-magazine": 20}])
    r = ok(unchanged(rt, lambda: rt.invoke("ap_entity", {"unit_number": 603})))
    assert r["inventories"] == {"ammo": {"firearm-magazine": 20}}


def test_entity_other_force_has_no_inventories(rt):
    rt.add_entity(name="wooden-chest", type="container", x=2, y=2, unit_number=602,
                  force={"name": "enemy"}, inventories=[{"wood": 5}])
    r = ok(rt.invoke("ap_entity", {"unit_number": 602}))
    assert r["force"] == "enemy" and "inventories" not in r


def test_entity_too_far_and_bad_args(rt):
    rt.add_entity(name="wooden-chest", type="container", x=70, y=0, unit_number=603)
    rt.lua.execute("game.get_entity_by_unit_number = nil")  # found among your own buildings
    bad(rt.invoke("ap_entity", {"unit_number": 603}), "is at (70, 0), 70 tiles from you")
    bad(rt.invoke("ap_entity", {"unit_number": 9999}), "within 64 tiles")
    bad(rt.invoke("ap_entity", {"unit_number": 0}), "positive integer")
    bad(rt.invoke("ap_entity", {}), "unit_number")
    bad(rt.invoke("ap_entity", {"x": 1, "y": 1, "name": "stone-furnace"}), "no stone-furnace")


def test_entity_far_in_a_watched_chunk_is_read(rt):
    rt.add_entity(name="wooden-chest", type="container", x=200, y=0, unit_number=605,
                  inventories=[{"wood": 5}])
    rt.lua.execute("game.get_entity_by_unit_number = nil")
    bad(rt.invoke("ap_entity", {"unit_number": 605}), "not in a chunk your radars watch")
    rt.lua.execute("rawset(world.force, 'is_chunk_visible', function(s, c) return c.x == 6 end)")
    r = ok(rt.invoke("ap_entity", {"unit_number": 605}))
    assert r["remote"] == "radar" and r["inventories"] == {"chest": {"wood": 5}}


def test_entity_far_and_not_seen_is_not_told(rt):
    rt.add_entity(name="wooden-chest", type="container", x=200, y=0, unit_number=606,
                  force={"name": "enemy"})
    rt.lua.execute("world.uncharted['6,0'] = true")
    r = bad(rt.invoke("ap_entity", {"unit_number": 606}), "within 64 tiles")
    assert "200" not in r["detail"]


def test_entity_too_far_by_lookup(rt):
    rt.add_entity(name="wooden-chest", type="container", x=80, y=0, unit_number=604)
    bad(rt.invoke("ap_entity", {"unit_number": 604}), "farther than 64")


def test_entity_needs_a_run(lua_mod):
    r = lua_mod.invoke("ap_entity", json.dumps({"unit_number": 1}))
    assert r["ok"] is False and r["error"] == "no_run"


# ------------------------------------------------------------------ ap_data

def test_data_recipe(rt):
    r = ok(unchanged(rt, lambda: rt.invoke("ap_data", {"recipe": "iron-gear-wheel"})))
    assert r["kind"] == "recipe" and r["seconds"] == 0.5
    assert r["ingredients"] == [{"type": "item", "name": "iron-plate", "amount": 2}]
    assert r["products"] == [{"type": "item", "name": "iron-gear-wheel", "amount": 1}]
    assert r["enabled"] is True and r["hand_craftable"] is True
    assert r["categories"] == ["crafting"]
    assert sorted(r["made_in"]) == ["assembling-machine-1", "assembling-machine-2"]


def test_data_smelting_recipe_is_not_hand_craftable(rt):
    r = ok(rt.invoke("ap_data", {"recipe": "iron-plate"}))
    assert r["hand_craftable"] is False and r["made_in"] == ["stone-furnace"]
    assert r["seconds"] == 3.2
    r = ok(rt.invoke("ap_data", {"recipe": "electronic-circuit"}))
    assert r["enabled"] is False


def test_data_item_and_entity_and_technology(rt):
    r = ok(rt.invoke("ap_data", {"item": "coal"}))
    assert r["kind"] == "item" and r["stack_size"] == 50 and r["fuel_value_mj"] == 4
    r = ok(rt.invoke("ap_data", {"item": "stone-furnace"}))
    assert r["place_result"] == "stone-furnace" and "fuel_value_mj" not in r
    r = ok(rt.invoke("ap_data", {"entity": "pipe-to-ground"}))
    assert r["kind"] == "entity" and r["max_underground_distance"] == 10
    assert r["size"] == [1, 1]
    r = ok(rt.invoke("ap_data", {"entity": "small-electric-pole"}))
    assert r["wire_reach"] == 7.5
    r = ok(rt.invoke("ap_data", {"entity": "stone-furnace"}))
    assert r["crafting_categories"] == ["smelting"] and r["crafting_speed"] == 1
    assert r["size"] == [2, 2]
    r = ok(rt.invoke("ap_data", {"technology": "automation"}))
    assert r["kind"] == "technology" and r["unlocks"] == ["assembling-machine-1"]
    assert r["researched"] is False


def test_data_drill_and_inserter_offsets_for_every_direction(rt):
    """Relative to the entity's centre, turned clockwise from the prototype's (north) vector: the
    numbers measured on 2.1.25 (tests_ingame/test_ingame_wait.py places them and compares)."""
    rt.lua.execute("""
local d = prototypes.entity["burner-mining-drill"]
d.mining_speed, d.mining_drill_radius = 0.25, 0.99
d.resource_categories = { ["basic-solid"] = true }
d.vector_to_place_result = { -0.35, -1.3 }
local i = prototypes.entity["burner-inserter"]
i.inserter_pickup_position, i.inserter_drop_position = { 0, -1 }, { 0, 1.2 }
""")
    r = ok(unchanged(rt, lambda: rt.invoke("ap_data", {"entity": "burner-mining-drill"})))
    assert r["drop_offset"] == {"north": {"x": -0.35, "y": -1.3}, "east": {"x": 1.3, "y": -0.35},
                                "south": {"x": 0.35, "y": 1.3}, "west": {"x": -1.3, "y": 0.35}}
    assert "pickup_offset" not in r
    r = ok(rt.invoke("ap_data", {"entity": "burner-inserter"}))
    assert r["pickup_offset"] == {"north": {"x": 0, "y": -1}, "east": {"x": 1, "y": 0},
                                  "south": {"x": 0, "y": 1}, "west": {"x": -1, "y": 0}}
    assert r["drop_offset"] == {"north": {"x": 0, "y": 1.2}, "east": {"x": -1.2, "y": 0},
                                "south": {"x": 0, "y": -1.2}, "west": {"x": 1.2, "y": 0}}
    offsets = json.dumps([r["pickup_offset"], r["drop_offset"]])
    assert not re.search(r"-0(\.0)?[,}]", offsets), offsets  # no negative zeros
    r = ok(rt.invoke("ap_data", {"entity": "stone-furnace"}))
    assert "drop_offset" not in r and "pickup_offset" not in r


@pytest.mark.parametrize("args,says", [
    ({}, "exactly one"),
    ({"recipe": "iron-gear-wheel", "item": "coal"}, "exactly one"),
    ({"recipe": ""}, "must be a name"),
    ({"recipe": 5}, "must be a name"),
    ({"recipe": "nope"}, "unknown recipe nope"),
    ({"item": "nope"}, "unknown item"),
    ({"entity": "nope"}, "unknown entity"),
    ({"technology": "nope"}, "unknown technology"),
])
def test_data_bad_args(rt, args, says):
    bad(rt.invoke("ap_data", args), says)


# ------------------------------------------------------------------ ap_production

def test_production_per_minute_and_totals(rt):
    rt.lua.execute("""world.flows['iron-plate'] = {input = 10, output = 4}
                      world.totals['iron-plate'] = {input = 25, output = 9}""")
    r = ok(unchanged(rt, lambda: rt.invoke("ap_production", {"items": ["iron-plate", "coal"]})))
    assert r["seconds"] == 60 and r["surface"] == "nauvis"
    assert r["items"]["iron-plate"] == {"produced_per_min": 10, "consumed_per_min": 4,
                                        "produced": 10, "consumed": 4,
                                        "produced_total": 25, "consumed_total": 9}
    assert r["items"]["coal"]["produced_per_min"] == 0
    r = ok(rt.invoke("ap_production", {"items": ["iron-plate"], "seconds": 600}))
    assert r["items"]["iron-plate"]["produced_per_min"] == 1
    assert r["items"]["iron-plate"]["produced"] == 10
    r = ok(rt.invoke("ap_production", {"fluids": ["water"], "seconds": 3600}))
    assert "items" not in r and r["fluids"]["water"]["produced_total"] == 0


@pytest.mark.parametrize("args,says", [
    ({}, "give items"),
    ({"items": []}, "give items"),
    ({"items": "iron-plate"}, "list"),
    ({"items": {"a": 1}}, "list"),
    ({"items": ["nope"]}, "unknown item nope"),
    ({"fluids": ["iron-plate"]}, "unknown fluid"),
    ({"items": ["iron-plate"], "seconds": 5}, "60, 600 or 3600"),
    ({"items": ["coal"] * 21}, "at most 20"),
])
def test_production_bad_args(rt, args, says):
    bad(rt.invoke("ap_production", args), says)
