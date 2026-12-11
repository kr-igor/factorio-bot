"""actions/transfer.lua (insert / take) against the fake world: within reach_distance of a
building of the character's force; insert goes where the building's own insert puts it, take from
the chosen inventory; only what moved leaves its side (character + building sums unchanged);
blocked <=> nothing moved; instant (no tick runs)."""
import json
import pytest


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def give(rt, **items):
    for k, v in items.items():
        rt.character.inventory.insert(rt.lua.table_from({"name": k.replace("_", "-"), "count": v}))


def ent_items(e):
    out = {}
    for i in range(1, len(e.inventories) + 1):
        for k, v in e.inventories[i]["items"].items():
            out[k] = out.get(k, 0) + int(v)
    return out


def total(rt, e):
    out = dict(inv(rt))
    for k, v in ent_items(e).items():
        out[k] = out.get(k, 0) + v
    return out


def furnace(rt, x=3, y=0, unit=70, inventories=None):
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=inventories or [])


def drill(rt, x=-3, y=0, unit=71):
    return rt.add_entity(name="burner-mining-drill", type="mining-drill", x=x, y=y,
                         unit_number=unit, half=0.7)


def chest(rt, x=0, y=3, unit=72, inventories=None):
    return rt.add_entity(name="wooden-chest", type="container", x=x, y=y, unit_number=unit,
                         half=0.35, inventories=inventories or [])


def run(rt, kind, cid="t1", **args):
    tick = rt.game.tick
    r = rt.act(cid, kind, args)
    s = rt.status(cid) if r.get("ok") is not False else r
    if r.get("ok") is not False:
        assert s["status"] != "running"
        assert rt.game.tick_paused is True and rt.game.tick == tick  # instant: no tick ran
        assert s["report"]["ticks"] == 0
    return s


# ------------------------------------------------------------------ insert

def test_insert_fuel_and_ore_into_a_furnace(rt):
    give(rt, coal=20, iron_ore=30)
    f = furnace(rt)
    before = total(rt, f)
    s = run(rt, "insert", "a", unit_number=70, item="coal", count=5)
    assert s["status"] == "finished" and s["report"]["moved"] == {"coal": 5}
    s = run(rt, "insert", "b", unit_number=70, item="iron-ore", count=30)
    assert s["status"] == "finished" and s["report"]["moved"] == {"iron-ore": 30}
    assert "short" not in s["report"]
    assert s["report"]["contents"] == {"fuel": {"coal": 5}, "input": {"iron-ore": 30}}
    assert f.inventories[1]["items"]["coal"] == 5 and f.inventories[2]["items"]["iron-ore"] == 30
    assert inv(rt) == {"coal": 15}
    assert total(rt, f) == before  # conservation
    assert s["report"]["target"] == {"name": "stone-furnace", "unit_number": 70,
                                     "position": {"x": 3, "y": 0}}


def test_insert_coal_into_a_burner_drill_and_a_chest(rt):
    give(rt, coal=10, iron_plate=40)
    d, c = drill(rt), chest(rt)
    assert run(rt, "insert", "a", unit_number=71, item="coal", count=10)["report"]["moved"] == \
        {"coal": 10}
    s = run(rt, "insert", "b", unit_number=72, item="iron-plate", count=40)
    assert s["status"] == "finished" and s["report"]["contents"] == {"chest": {"iron-plate": 40}}
    assert inv(rt) == {} and ent_items(d) == {"coal": 10}


def test_insert_partial_is_finished_with_short(rt):
    give(rt, iron_ore=80)
    f = furnace(rt, inventories=[{}, {"iron-ore": 10}])
    before = total(rt, f)
    s = run(rt, "insert", unit_number=70, item="iron-ore", count=60)
    assert s["status"] == "finished"
    r = s["report"]
    assert r["moved"] == {"iron-ore": 40} and r["short"] == 20
    assert r["short_reason"] == "not_accepted"
    assert inv(rt) == {"iron-ore": 40} and total(rt, f) == before


def test_insert_is_capped_at_the_stack_size_per_slot(rt):
    # the game's entity.insert overfills a furnace's input slot (70 iron ore, stack 50); a
    # player's click stops at 50: the rest stays with the character
    give(rt, iron_ore=100)
    f = furnace(rt)
    before = total(rt, f)
    s = run(rt, "insert", unit_number=70, item="iron-ore", count=100)
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-ore": 50}
    assert r["short"] == 50 and r["short_reason"] == "not_accepted" and r["capped"] == 20
    assert ent_items(f) == {"iron-ore": 50} and inv(rt) == {"iron-ore": 50}
    assert total(rt, f) == before
    s = run(rt, "insert", "t2", unit_number=70, item="iron-ore", count=5)
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted")
    assert s["report"]["capped"] == 5 and ent_items(f) == {"iron-ore": 50}
    assert inv(rt) == {"iron-ore": 50}


def test_insert_not_accepted_changes_nothing(rt):
    give(rt, iron_plate=5, iron_ore=5)
    f = furnace(rt, inventories=[{}, {"iron-ore": 50}])
    s = run(rt, "insert", "a", unit_number=70, item="iron-plate", count=5)  # not smeltable here
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted")
    assert s["report"]["moved"] == {} and "detail" in s["report"]
    s = run(rt, "insert", "b", unit_number=70, item="iron-ore", count=5)  # source full
    assert (s["status"], s["reason"]) == ("blocked", "not_accepted")
    assert inv(rt) == {"iron-plate": 5, "iron-ore": 5} and ent_items(f) == {"iron-ore": 50}


def test_insert_item_not_held_or_too_few(rt):
    give(rt, coal=3)
    f = furnace(rt)
    s = run(rt, "insert", "a", unit_number=70, item="wood", count=1)
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["have"] == 0
    s = run(rt, "insert", "b", unit_number=70, item="coal", count=5)
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["have"] == 3
    assert inv(rt) == {"coal": 3} and ent_items(f) == {}


def test_insert_out_of_reach_changes_nothing(rt):
    give(rt, coal=5)
    f = furnace(rt, x=12)
    s = run(rt, "insert", unit_number=70, item="coal", count=5)
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert "walk closer" in s["report"]["detail"]
    assert inv(rt) == {"coal": 5} and ent_items(f) == {}


@pytest.mark.parametrize("args", [
    {"item": "coal", "count": 1},                                 # no unit_number
    {"unit_number": 999, "item": "coal", "count": 1},             # no such entity
    {"unit_number": 70, "item": "unobtainium", "count": 1},
    {"unit_number": 70, "item": "coal", "count": 0},
    {"unit_number": 70, "item": "coal", "count": -3},
    {"unit_number": 70, "item": "coal", "count": 1.5},
    {"unit_number": 70, "item": "coal"},
    {"unit_number": 70, "count": 1},
])
def test_insert_bad_args(rt, args):
    give(rt, coal=5)
    furnace(rt)
    r = rt.act("t1", "insert", args)
    assert r["ok"] is False and r["error"] == "bad_args"
    assert inv(rt) == {"coal": 5}


def test_insert_into_a_tree_or_another_force_is_bad_args(rt):
    give(rt, coal=5)
    rt.add_entity(name="tree-01", type="tree", x=2, y=0, unit_number=80)
    rt.add_entity(name="wooden-chest", type="container", x=0, y=2, unit_number=81,
                  force="enemy")
    for unit in (80, 81):
        r = rt.act(f"t{unit}", "insert", {"unit_number": unit, "item": "coal", "count": 1})
        assert r["ok"] is False and r["error"] == "bad_args"


# ------------------------------------------------------------------ take

def test_take_plates_from_a_furnace_output_by_default(rt):
    f = furnace(rt, inventories=[{"coal": 4}, {"iron-ore": 3}, {"iron-plate": 7}])
    before = total(rt, f)
    s = run(rt, "take", unit_number=70)
    assert s["status"] == "finished"
    r = s["report"]
    assert r["moved"] == {"iron-plate": 7} and r["inventory"] == "output"
    assert r["contents"] == {"fuel": {"coal": 4}, "input": {"iron-ore": 3}}
    assert inv(rt) == {"iron-plate": 7} and total(rt, f) == before


def test_take_a_count_of_an_item_from_fuel(rt):
    f = furnace(rt, inventories=[{"coal": 10}])
    s = run(rt, "take", unit_number=70, item="coal", count=4, inventory="fuel")
    assert s["status"] == "finished" and s["report"]["moved"] == {"coal": 4}
    assert ent_items(f) == {"coal": 6} and inv(rt) == {"coal": 4}


def test_take_more_than_exists_moves_what_is_there(rt):
    f = furnace(rt, inventories=[{}, {}, {"iron-plate": 3}])
    s = run(rt, "take", unit_number=70, item="iron-plate", count=10)
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-plate": 3}
    assert r["short"] == 7 and r["short_reason"] == "only_had" and r["have"] == 3
    assert ent_items(f) == {} and inv(rt) == {"iron-plate": 3}


def test_take_from_a_chest_and_any(rt):
    c = chest(rt, inventories=[{"wood": 5, "stone": 3}])
    s = run(rt, "take", "a", unit_number=72, item="stone")
    assert s["report"]["moved"] == {"stone": 3} and s["report"]["inventory"] == "chest"
    f = furnace(rt, inventories=[{"coal": 2}, {"iron-ore": 1}, {"iron-plate": 1}])
    s = run(rt, "take", "b", unit_number=70, inventory="any")
    assert s["report"]["moved"] == {"coal": 2, "iron-ore": 1, "iron-plate": 1}
    assert ent_items(f) == {} and ent_items(c) == {"wood": 5}


def test_take_nothing_there_is_no_item(rt):
    furnace(rt, inventories=[{"coal": 2}])
    s = run(rt, "take", unit_number=70)
    assert (s["status"], s["reason"]) == ("blocked", "no_item") and s["report"]["have"] == 0
    assert inv(rt) == {}


def test_take_into_a_full_character(rt):
    rt.character.inventory.slots = 1
    give(rt, wood=100)
    f = furnace(rt, inventories=[{}, {}, {"iron-plate": 5}])
    s = run(rt, "take", unit_number=70)
    assert (s["status"], s["reason"]) == ("blocked", "full")
    assert s["report"]["moved"] == {} and ent_items(f) == {"iron-plate": 5}
    assert inv(rt) == {"wood": 100}


def test_take_partial_when_the_character_fills_up(rt):
    rt.character.inventory.slots = 2
    give(rt, wood=100, iron_plate=60)  # room for 40 plates
    f = furnace(rt, inventories=[{}, {}, {"iron-plate": 50}])
    before = total(rt, f)
    s = run(rt, "take", unit_number=70)
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"iron-plate": 40}
    assert r["short"] == 10 and r["short_reason"] == "full" and r["stayed"] == {"iron-plate": 10}
    assert ent_items(f) == {"iron-plate": 10} and total(rt, f) == before


def test_take_out_of_reach(rt):
    f = furnace(rt, x=-12, inventories=[{}, {}, {"iron-plate": 5}])
    s = run(rt, "take", unit_number=70)
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert ent_items(f) == {"iron-plate": 5} and inv(rt) == {}


@pytest.mark.parametrize("args", [
    {"unit_number": 71},                               # a drill has no output, chest or ammo
    {"unit_number": 71, "inventory": "output"},
    {"unit_number": 70, "inventory": "modules"},
    {"unit_number": 70, "count": 3},                   # count without item
    {"unit_number": 70, "item": "coal", "count": 0},
    {"unit_number": 70, "item": "nope"},
    {"unit_number": 999},
])
def test_take_bad_args(rt, args):
    furnace(rt, inventories=[{"coal": 2}])
    drill(rt)
    r = rt.act("t1", "take", args)
    assert r["ok"] is False and r["error"] == "bad_args", r


def test_take_fuel_from_a_drill(rt):
    d = drill(rt)
    d.inventories[1]["items"]["coal"] = 3
    s = run(rt, "take", unit_number=71, inventory="fuel")
    assert s["report"]["moved"] == {"coal": 3} and ent_items(d) == {}


# ------------------------------------------------------------------ ammo (turrets, vehicles)

def turret(rt, x=2, y=2, unit=60, inventories=None):
    return rt.add_entity(name="gun-turret", type="ammo-turret", x=x, y=y, unit_number=unit,
                         half=0.9, inventories=inventories or [])


def test_magazines_into_a_gun_turret_and_back(rt):
    give(rt, firearm_magazine=150)
    t = turret(rt)
    before = total(rt, t)
    s = run(rt, "insert", "a", unit_number=60, item="firearm-magazine", count=30)
    assert s["status"] == "finished" and s["report"]["moved"] == {"firearm-magazine": 30}
    assert s["report"]["contents"] == {"ammo": {"firearm-magazine": 30}}
    # one slot, stack 100: a click stops there; the rest stays with the character
    s = run(rt, "insert", "b", unit_number=60, item="firearm-magazine", count=120)
    r = s["report"]
    assert s["status"] == "finished" and r["moved"] == {"firearm-magazine": 70}
    assert r["short"] == 50 and r["short_reason"] == "not_accepted"
    assert ent_items(t) == {"firearm-magazine": 100} and total(rt, t) == before
    # take: a turret's default inventory is its ammo
    s = run(rt, "take", "c", unit_number=60, item="firearm-magazine", count=40)
    assert s["status"] == "finished" and s["report"]["inventory"] == "ammo"
    assert s["report"]["moved"] == {"firearm-magazine": 40}
    assert ent_items(t) == {"firearm-magazine": 60} and inv(rt) == {"firearm-magazine": 90}
    s = run(rt, "take", "d", unit_number=60, inventory="ammo")
    assert s["report"]["moved"] == {"firearm-magazine": 60} and ent_items(t) == {}
    assert total(rt, t) == before


def test_a_turret_takes_only_ammo_its_gun_fires(rt):
    give(rt, iron_plate=10, rocket=5, coal=5)
    t = turret(rt)
    before = total(rt, t)
    for i, item in enumerate(["iron-plate", "rocket", "coal"]):
        s = run(rt, "insert", f"x{i}", unit_number=60, item=item, count=5)
        assert (s["status"], s["reason"]) == ("blocked", "not_accepted"), s
    assert ent_items(t) == {} and total(rt, t) == before


def test_take_with_inventory_ammo_from_a_building_without_one_is_bad_args(rt):
    furnace(rt, inventories=[{"coal": 2}])
    r = rt.act("t1", "take", {"unit_number": 70, "inventory": "ammo"})
    assert r["ok"] is False and r["error"] == "bad_args" and "no ammo" in r["detail"], r


def test_a_cars_ammo_slot_and_trunk(rt):
    c = rt.add_entity(name="car", type="car", x=2, y=2, unit_number=61, half=1.0,
                      inventories=[{}, {"stone": 4}, {"firearm-magazine": 10}])
    s = run(rt, "take", "a", unit_number=61)  # default: the trunk (chest)
    assert s["report"]["inventory"] == "chest" and s["report"]["moved"] == {"stone": 4}
    s = run(rt, "take", "b", unit_number=61, inventory="ammo")
    assert s["report"]["moved"] == {"firearm-magazine": 10} and ent_items(c) == {}


def test_an_unknown_entity_name_is_bad_args_with_names_containing_it(rt):
    drill(rt)
    rt.lua.execute('world.unknown_names = {["mining-drill"] = true}')
    text = json.dumps(rt.invoke("ap_entity", {"x": -3, "y": 0, "name": "mining-drill"}))
    assert "unknown entity name 'mining-drill'" in text and "burner-mining-drill" in text
    assert "lua_error" not in text
