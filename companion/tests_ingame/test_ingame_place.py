"""place and pickup against the real game (2.1.25), server-only: no player exists, so every build
takes the checked fallback (path "fallback"). autopilot-devtools sets up the test character
(dev_teleport, dev_give), spills items (dev_spill), fills buildings (dev_insert) and removes what a
test built (dev_remove). The player path is checked on the player's client by the controller."""
import pytest

from test_ingame_actions import act, end_any_run, poll, start_run, status, teleport, wait_end

ORE = (24, 24)               # a 2x2 iron-ore spot on seed 424242 (ore tiles 23.5..24.5)
FURNACE_TICKS = 24           # stone furnace mining time 0.2 s / character mining speed 0.5
# The command sees 2 more: mining_state set in the command's first tick acts on the next, and the
# furnace is seen gone the tick after the last bit of progress (measured: 26).
PICKUP_TICKS = FURNACE_TICKS + 2


@pytest.fixture
def h(harness):
    end_any_run(harness)
    built = []
    harness.built = built
    yield harness
    end_any_run(harness)
    if built:
        harness.rcon("dev_remove", {"unit_numbers": built})


def stock(h, **items):
    r = h.rcon("dev_give", {"clear": True,
                            "items": {k.replace("_", "-"): v for k, v in items.items()}})
    assert r["ok"] is True, r
    return inventory(h)


def inventory(h):
    r = h.rcon("dev_give", {"items": {}})
    return {k: v for k, v in r["inventory"].items() if v}


def at(h, x, y, radius=0.5):
    r = h.rcon("dev_at", {"x": x, "y": y, "radius": radius})
    return [e for e in r["entities"] if e["type"] != "character"]


def ground(h, x, y, radius=1.0):
    return [e for e in at(h, x, y, radius) if e["type"] == "item-entity"]


def place(h, cid, **args):
    act(h, cid, "place", args)
    s = status(h, cid)
    assert s["status"] != "running", s
    if s["status"] == "finished":
        h.built.append(s["report"]["entity"]["unit_number"])
    return s


def setup(h, x=0, y=0, **items):
    teleport(h, x, y)
    stock(h, **items)
    start_run(h)


# ------------------------------------------------------------------ place

def test_furnace_in_reach(h):
    setup(h, stone_furnace=2)
    tick = poll(h)["tick"]
    s = place(h, "p1", item="stone-furnace", x=3.3, y=0.3)
    print("furnace", s)
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["path"] == "fallback" and "no player" in r["path_reason"]
    assert r["entity"]["name"] == "stone-furnace" and r["entity"]["position"] == {"x": 3, "y": 0}
    assert r["ticks"] == 0
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick  # instant: no tick ran
    assert inventory(h) == {"stone-furnace": 1}
    assert [e["name"] for e in at(h, 3, 0)] == ["stone-furnace"]


def test_burner_drill_facing_east_on_ore(h):
    setup(h, ORE[0] - 4, ORE[1] - 3, burner_mining_drill=1)
    s = place(h, "d1", item="burner-mining-drill", x=ORE[0], y=ORE[1], direction="east")
    print("drill", s)
    assert s["status"] == "finished", s
    assert s["report"]["entity"]["direction"] == "east"
    assert s["report"]["entity"]["position"] == {"x": ORE[0], "y": ORE[1]}
    drills = [e for e in at(h, *ORE) if e["name"] == "burner-mining-drill"]
    assert len(drills) == 1 and drills[0]["direction"] == "east"
    assert inventory(h) == {}


def test_out_of_reach_consumes_nothing(h):
    setup(h, stone_furnace=1)
    s = place(h, "o1", item="stone-furnace", x=12, y=0)  # box 11.3 > build distance 10
    print("out of reach", s)
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert "11.3" in s["report"]["detail"]
    assert inventory(h) == {"stone-furnace": 1} and at(h, 12, 0) == []


def test_on_water_cannot_place(h):
    water = h.rcon("dev_find", {"what": "water"})
    sx, sy = water["shore"]["x"], water["shore"]["y"]
    wx, wy = water["water"]["x"], water["water"]["y"]
    setup(h, sx, sy, stone_furnace=1)
    s = place(h, "w1", item="stone-furnace", x=wx, y=wy)
    print("water", s)
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place"), s
    assert inventory(h) == {"stone-furnace": 1}


def test_drill_off_ore_cannot_place(h):
    setup(h, burner_mining_drill=1)
    s = place(h, "d2", item="burner-mining-drill", x=4, y=0)
    print("off ore", s)
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place")
    assert inventory(h) == {"burner-mining-drill": 1} and at(h, 4, 0) == []


def test_no_item(h):
    setup(h, wood=5)
    s = place(h, "n1", item="stone-furnace", x=3, y=0)
    assert (s["status"], s["reason"]) == ("blocked", "no_item")
    assert inventory(h) == {"wood": 5} and at(h, 3, 0) == []


def test_bad_args_nothing_changes(h):
    setup(h, stone_furnace=1, iron_plate=5)
    for args in ({"item": "stone-furnace", "x": 3, "y": 0, "direction": "up"},
                 {"item": "iron-plate", "x": 3, "y": 0},
                 {"item": "no-such-item", "x": 3, "y": 0}):
        r = h.rcon("ap_act", {"command_id": "b" + str(len(args)) + args["item"],
                              "kind": "place", "args": args})
        assert r["ok"] is False and r["error"] == "bad_args", r
    assert inventory(h) == {"stone-furnace": 1, "iron-plate": 5}


def test_belt_rotation_fast_replace_net_zero(h):
    setup(h, transport_belt=2)
    s = place(h, "b1", item="transport-belt", x=3.3, y=0.8)
    assert s["status"] == "finished" and s["report"]["entity"]["position"] == {"x": 3.5,
                                                                                "y": 0.5}
    first = s["report"]["entity"]["unit_number"]
    assert inventory(h) == {"transport-belt": 1}
    s = place(h, "b2", item="transport-belt", x=3.5, y=0.5, direction="east")
    print("rotate", s)
    assert s["status"] == "finished", s
    r = s["report"]
    assert r["replaced"]["unit_number"] == first and r["replaced"]["direction"] == "north"
    assert r["entity"]["direction"] == "east"
    assert inventory(h) == {"transport-belt": 1}  # net 0: the old belt came back
    belts = [e for e in at(h, 3.5, 0.5, 0.3) if e["name"] == "transport-belt"]
    assert len(belts) == 1 and belts[0]["direction"] == "east"
    s = place(h, "b3", item="transport-belt", x=3.5, y=0.5, direction="east")
    assert (s["status"], s["reason"]) == ("blocked", "cannot_place")  # same direction
    assert inventory(h) == {"transport-belt": 1}


def test_furnace_over_an_item_on_the_ground_picks_it_up(h):
    setup(h, stone_furnace=1)
    assert h.rcon("dev_spill", {"name": "iron-plate", "x": 3.2, "y": 0.2})["placed"] is True
    assert len(ground(h, 3, 0)) == 1
    s = place(h, "g1", item="stone-furnace", x=3, y=0)
    print("ground", s)
    assert s["status"] == "finished", s
    assert s["report"]["picked_up"] == {"iron-plate": 1}
    assert inventory(h) == {"iron-plate": 1}
    assert ground(h, 3, 0) == []


# ------------------------------------------------------------------ pickup

def furnace_with_contents(h, cid="f1", x=3):
    s = place(h, cid, item="stone-furnace", x=x, y=0)
    assert s["status"] == "finished", s
    unit = s["report"]["entity"]["unit_number"]
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {"coal": 5, "iron-ore": 10}})
    assert r["contents"] == {"coal": 5, "iron-ore": 10}, r
    return unit


def test_pickup_furnace_with_contents(h):
    setup(h, stone_furnace=1)
    unit = furnace_with_contents(h)
    act(h, "u1", "pickup", {"unit_number": unit})
    s = wait_end(h, "u1")
    print("pickup", s["report"], "expected ticks", PICKUP_TICKS)
    assert s["status"] == "finished", s
    g = s["report"]["gained"]
    # the furnace started smelting while it was mined: one coal may be burning, one ore in the
    # furnace's hands (2.1.25 gives that ore back too)
    assert g["stone-furnace"] == 1 and g.get("coal", 0) in (4, 5) and g["iron-ore"] == 10, g
    assert set(g) <= {"stone-furnace", "coal", "iron-ore"}
    assert inventory(h) == g
    assert abs(s["report"]["ticks"] - PICKUP_TICKS) <= 1, s["report"]["ticks"]
    assert at(h, 3, 0) == [] and poll(h)["paused"] is True
    h.built.remove(unit)


def test_pickup_by_position(h):
    setup(h, stone_furnace=1)
    s = place(h, "f2", item="stone-furnace", x=-3, y=2)
    act(h, "u2", "pickup", {"x": -3, "y": 2, "name": "stone-furnace"})
    s = wait_end(h, "u2")
    assert s["status"] == "finished" and s["report"]["gained"] == {"stone-furnace": 1}, s
    h.built.clear()


def test_pickup_out_of_reach(h):
    setup(h, stone_furnace=1)
    unit = furnace_with_contents(h, x=8)
    teleport(h, -5, 0)  # box 12.3
    tick = poll(h)["tick"]
    act(h, "u3", "pickup", {"unit_number": unit})
    s = status(h, "u3")
    print("pickup out of reach", s)
    assert (s["status"], s["reason"]) == ("blocked", "out_of_reach")
    assert poll(h)["tick"] == tick and inventory(h) == {}
    assert [e["name"] for e in at(h, 8, 0)] == ["stone-furnace"]


def test_pickup_inventory_full_moves_nothing(h):
    setup(h, stone_furnace=1)
    unit = furnace_with_contents(h)
    stock(h, wood=79 * 100)  # 79 of 80 slots full: the furnace, coal and ore need 3
    act(h, "u4", "pickup", {"unit_number": unit})
    s = status(h, "u4")
    print("pickup full", s)
    assert (s["status"], s["reason"]) == ("blocked", "inventory_full")
    assert s["report"]["slots_needed"] == 3 and s["report"]["slots_free"] == 1
    assert inventory(h) == {"wood": 7900}
    r = h.rcon("dev_insert", {"unit_number": unit, "items": {}})
    assert r["contents"] == {"coal": 5, "iron-ore": 10}


def test_mine_refuses_a_building(h):
    setup(h, stone_furnace=1)
    s = place(h, "f5", item="stone-furnace", x=3, y=0)
    r = h.rcon("ap_act", {"command_id": "m5", "kind": "mine",
                          "args": {"unit_number": s["report"]["entity"]["unit_number"]}})
    assert r["ok"] is False and r["error"] == "bad_args" and "pickup" in r["detail"]


def test_inserter_report_names_both_ends_and_warns_when_one_is_empty(h):
    # measured: an inserter facing north picks up 1 tile north and drops 1.2 tiles south
    setup(h, wooden_chest=2, inserter=2)
    a = place(h, "c1", item="wooden-chest", x=3.5, y=-1.5)
    b = place(h, "c2", item="wooden-chest", x=3.5, y=0.5)
    assert a["status"] == b["status"] == "finished"
    s = place(h, "i1", item="inserter", x=3.5, y=-0.5, direction="north")
    r = s["report"]
    print("between chests:", r)
    assert r["takes_from"]["unit_number"] == a["report"]["entity"]["unit_number"]
    assert r["drops_into"]["unit_number"] == b["report"]["entity"]["unit_number"]
    assert "warning" not in r
    # south of chest B facing north: picks from B, drops onto the empty tile below
    s = place(h, "i2", item="inserter", x=3.5, y=1.5, direction="north")
    r = s["report"]
    print("one end:", r)
    assert r["takes_from"]["unit_number"] == b["report"]["entity"]["unit_number"]
    assert r["drops_into"] == "nothing"
    assert "drops onto the ground" in r["warning"] and "face it south" in r["warning"]
