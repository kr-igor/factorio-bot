"""actions/pickup.lua against the fake world: a building of the character's force, in reach,
selected exactly and mined with mining_state held every tick at real mining time; contents and
the building's item come back (the game moves them); refusals before anything changes."""
import pytest


def pickup(rt, cid="c1", **args):
    return rt.act(cid, "pickup", args)


def inv(rt):
    return {k: int(v) for k, v in rt.character.inventory["items"].items()}


def furnace(rt, x=3, y=0, unit=70, contents=True, **kw):
    default = [{"coal": 5}, {"iron-ore": 10}, {"iron-plate": 2}] if contents else []
    inventories = kw.pop("inventories", default)
    return rt.add_entity(name="stone-furnace", type="furnace", x=x, y=y, unit_number=unit,
                         half=0.7, inventories=inventories, **kw)


def test_pickup_a_furnace_with_contents(rt):
    f = furnace(rt)
    assert pickup(rt, unit_number=70)["ok"] is True
    assert rt.game.tick_paused is False
    rt.run_ticks(100)
    s = rt.status("c1")
    assert s["status"] == "finished" and rt.game.tick_paused is True
    assert f.valid is False
    assert s["report"]["gained"] == {"stone-furnace": 1, "coal": 5, "iron-ore": 10,
                                     "iron-plate": 2}
    assert s["report"]["target"] == {"name": "stone-furnace", "unit_number": 70,
                                     "position": {"x": 3, "y": 0}}
    assert 30 <= s["report"]["ticks"] <= 32  # the fake world's mining time: not instant
    assert inv(rt) == {"stone-furnace": 1, "coal": 5, "iron-ore": 10, "iron-plate": 2}
    assert rt.character.mining_state["mining"] is False
    assert rt.character.writes.mining >= 30  # re-asserted every tick


def test_pickup_by_position_and_name(rt):
    f = furnace(rt, contents=False)
    pickup(rt, x=3.2, y=0.1, name="stone-furnace")
    rt.run_ticks(100)
    assert rt.status("c1")["status"] == "finished" and f.valid is False
    assert inv(rt) == {"stone-furnace": 1}


def test_pickup_out_of_reach_changes_nothing(rt):
    f = furnace(rt, x=12, contents=True)
    pickup(rt, unit_number=70)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert rt.game.tick_paused is True and rt.run_ticks(1) == 0
    assert f.valid is True and inv(rt) == {} and rt.character.writes.mining == 0


def test_pickup_inventory_full_is_refused_before_starting(rt):
    rt.character.inventory.slots = 3
    rt.character.inventory.insert(rt.lua.table_from({"name": "wood", "count": 100}))
    furnace(rt)  # furnace + coal + ore + plates need 4 slots, 2 are free
    pickup(rt, unit_number=70)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full")
    assert s["report"]["slots_needed"] == 4 and s["report"]["slots_free"] == 2
    assert rt.character.writes.mining == 0 and inv(rt) == {"wood": 100}


def test_pickup_fits_into_partial_stacks(rt):
    rt.character.inventory.slots = 3
    rt.character.inventory.insert(rt.lua.table_from({"name": "wood", "count": 100}))
    rt.character.inventory.insert(rt.lua.table_from({"name": "coal", "count": 10}))
    furnace(rt, inventories=[{"coal": 5}])  # coal into the partial stack, the furnace: 1 slot
    pickup(rt, unit_number=70)
    rt.run_ticks(100)
    assert rt.status("c1")["status"] == "finished"
    assert inv(rt) == {"wood": 100, "coal": 15, "stone-furnace": 1}


@pytest.mark.parametrize("spec,why", [
    ({"name": "tree-01", "type": "tree", "x": 2, "y": 0}, "mine"),
    ({"name": "iron-ore", "type": "resource", "x": 1.5, "y": 0.5, "amount": 5}, "mine"),
    ({"name": "stone-furnace", "type": "furnace", "x": 3, "y": 0, "force": "enemy"},
     "not your"),
    ({"name": "stone-furnace", "type": "furnace", "x": 3, "y": 0, "minable": False},
     "cannot be picked up"),
])
def test_pickup_refuses_what_is_not_your_building(rt, spec, why):
    rt.add_entity(unit_number=70, **spec)
    out = pickup(rt, unit_number=70)
    assert out["ok"] is False and out["error"] == "bad_args" and why in out["detail"]


@pytest.mark.parametrize("args", [{}, {"unit_number": 999}, {"unit_number": -1},
                                  {"x": 3, "y": 0}, {"unit_number": 70, "x": 3, "y": 0}])
def test_pickup_bad_args(rt, args):
    furnace(rt)
    assert pickup(rt, **args)["error"] == "bad_args"


def test_mine_refuses_a_building_and_points_to_pickup(rt):
    furnace(rt)
    out = rt.act("m", "mine", {"unit_number": 70})
    assert out["error"] == "bad_args" and "pickup" in out["detail"]


def test_pickup_cannot_select(rt):
    rt.world.select_mode = "none"
    f = furnace(rt)
    pickup(rt, unit_number=70)
    rt.run_ticks(5)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_select") and f.valid is True
    assert rt.character.mining_state["mining"] is False


def test_pickup_no_progress(rt):
    rt.world.refuse_mining = True
    f = furnace(rt)
    pickup(rt, unit_number=70)
    rt.run_ticks(200)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("blocked", "no_progress") and f.valid is True
    assert 120 <= s["report"]["ticks"] <= 122


def test_pickup_target_gone_without_gain(rt):
    f = furnace(rt)
    pickup(rt, unit_number=70)
    rt.run_ticks(3)
    f.valid = False
    rt.run_ticks(1)
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "target_gone")


def test_pickup_interrupted_by_damage_and_take_back(rt):
    f = furnace(rt)
    pickup(rt, unit_number=70)
    rt.run_ticks(3)
    rt.damage_character()
    s = rt.status("c1")
    assert (s["status"], s["reason"]) == ("interrupted", "damaged") and f.valid is True
    assert rt.character.mining_state["mining"] is False
    pickup(rt, "c2", unit_number=70)
    rt.run_ticks(3)
    rt.m.press("autopilot-move-up")
    s = rt.status("c2")
    assert (s["status"], s["reason"]) == ("interrupted", "take_back")
    assert rt.character.mining_state["mining"] is False


def test_moved_out_of_reach_while_picking_up(rt):
    furnace(rt)
    pickup(rt, unit_number=70)
    rt.run_ticks(3)
    rt.character.position = rt.lua.table_from({"x": 50, "y": 0})
    rt.run_ticks(1)
    assert rt.status("c1")["reason"] == "out_of_reach"


def test_pickup_by_unit_number_the_game_cannot_look_up(rt):
    """2.1.25: get_entity_by_unit_number is nil for prototypes without the get-by-unit-number flag
    (a stone furnace): the entities around the character are searched instead."""
    rt.game.get_entity_by_unit_number = rt.lua.eval("function() return nil end")
    f = furnace(rt, contents=False)
    pickup(rt, unit_number=70)
    rt.run_ticks(100)
    assert rt.status("c1")["status"] == "finished" and f.valid is False
    furnace(rt, x=80, unit=71)
    pickup(rt, "c2", unit_number=71)  # farther than the search radius: one of yours, found
    s = rt.status("c2")
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert s["report"]["target"]["position"] == {"x": 80, "y": 0}  # where to walk
    rt.add_entity(name="stone-furnace", type="furnace", x=90, y=0, unit_number=72,
                  force={"name": "enemy"})
    out = pickup(rt, "c3", unit_number=72)  # not yours and beyond 64 tiles: not looked up
    assert out["error"] == "bad_args" and "64" in out["detail"]
    out = pickup(rt, "c4", unit_number=999)
    assert out["error"] == "bad_args" and "no building of yours" in out["detail"]
