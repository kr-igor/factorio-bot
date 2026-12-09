"""wait, ap_entity, ap_data and ap_production against the real game (2.1.25), server-only (the
test character). Buildings are placed with the real `place` (fallback path) and removed
afterwards; autopilot-devtools fills them (dev_insert) and presses the take-back key
(dev_press_input). Smelting: an iron plate takes 192 ticks in a stone furnace (3.2 s, speed 1)."""
import time

from test_ingame_actions import (act, end_any_run, open_ground, poll, start_run, status,
                                 teleport, wait_end)
from test_ingame_place import h, stock  # noqa: F401  (h is a fixture)
from test_ingame_transfer import ORE, build

PLATE_TICKS = 192


def setup(h, x=0, y=0, **items):
    teleport(h, x, y)
    stock(h, **items)
    start_run(h)


def rcon_ok(h, cmd, args):
    r = h.rcon(cmd, args)
    assert r["ok"] is True, r
    return r


def fuelled_furnace(h, ore=10, coal=5, x=3, y=0):
    unit = build(h, "f", "stone-furnace", x, y)
    r = rcon_ok(h, "dev_insert", {"unit_number": unit, "items": {"iron-ore": ore, "coal": coal}})
    assert r["inserted"] == {"iron-ore": ore, "coal": coal}, r
    return unit


# ------------------------------------------------------------------ wait

def test_wait_until_a_furnace_holds_3_plates(h):
    setup(h, stone_furnace=1)
    unit = fuelled_furnace(h)
    tick = poll(h)["tick"]
    act(h, "w1", "wait", {"until": {"entity_output": {"unit_number": unit, "item": "iron-plate",
                                                      "count": 3}}, "max_ticks": 2000})
    s = wait_end(h, "w1", timeout_s=40)
    print("wait 3 plates", s["report"], "ticks", poll(h)["tick"] - tick)
    assert s["status"] == "finished" and s.get("reason") is None, s
    r = s["report"]
    assert r["condition_met"] is True and r["value"] == 3
    # 3 x 192 smelting ticks, plus a few: the furnace starts on the first running tick, the
    # plate shows up in the output the tick after it is done
    assert 3 * PLATE_TICKS <= r["waited"] <= 3 * PLATE_TICKS + 5, r
    assert r["waited"] == r["ticks"]
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick + r["waited"]

    # the furnace in detail
    e = rcon_ok(h, "ap_entity", {"unit_number": unit})
    print("furnace", e)
    assert e["name"] == "stone-furnace" and e["entity_status"] == "working"
    assert e["recipe"] == "iron-plate" and 0 <= e["crafting_progress"] < 1
    assert e["inventories"]["output"] == {"iron-plate": 3}
    assert e["inventories"]["input"]["iron-ore"] in (6, 7)  # the 4th may have started
    assert e["burner"]["burning"] == "coal" and e["burner"]["remaining_mj"] > 0

    # production: plates made within the last game minute
    pr = rcon_ok(h, "ap_production", {"items": ["iron-plate", "iron-ore"]})
    print("production", pr)
    plates = pr["items"]["iron-plate"]
    assert plates["produced_per_min"] > 0 and plates["produced"] >= 3
    assert plates["produced_total"] >= 3
    assert pr["items"]["iron-ore"]["consumed_per_min"] > 0
    water = rcon_ok(h, "ap_production", {"fluids": ["water"], "seconds": 3600})
    assert set(water["fluids"]["water"]) == {"produced_per_min", "consumed_per_min", "produced",
                                             "consumed", "produced_total", "consumed_total"}
    pr10 = rcon_ok(h, "ap_production", {"items": ["iron-plate"], "seconds": 600})
    # per minute over ten minutes: the same plates spread over 10 times the window
    assert abs(pr10["items"]["iron-plate"]["produced_per_min"] * 10 -
               pr10["items"]["iron-plate"]["produced"]) < 0.05, pr10


def test_wait_ticks_120_exactly(h):
    setup(h)
    tick = poll(h)["tick"]
    act(h, "w1", "wait", {"ticks": 120})
    s = wait_end(h, "w1")
    print("wait 120", s["report"])
    assert s["status"] == "finished" and s["report"]["waited"] == 120
    assert s["report"]["ticks"] == 120
    p = poll(h)
    assert p["paused"] is True and p["tick"] == tick + 120
    time.sleep(0.3)
    assert poll(h)["tick"] == tick + 120


def test_wait_already_met_and_max_ticks(h):
    setup(h, coal=5)
    tick = poll(h)["tick"]
    act(h, "w1", "wait", {"until": {"item_count": {"name": "coal", "count": 5}}})
    s = status(h, "w1")
    assert s["status"] == "finished" and s["report"]["waited"] == 0
    assert poll(h)["tick"] == tick
    act(h, "w2", "wait", {"until": {"item_count": {"name": "coal", "count": 6}}, "max_ticks": 30})
    s = wait_end(h, "w2")
    assert (s["status"], s["reason"]) == ("finished", "max_ticks")
    assert s["report"]["condition_met"] is False and s["report"]["waited"] == 30
    assert poll(h)["tick"] == tick + 30


def test_take_back_during_wait(h):
    setup(h)
    act(h, "w1", "wait", {"ticks": 3000})
    time.sleep(0.3)
    assert status(h, "w1")["status"] == "running"
    h.rcon("dev_press_input", {})
    s = status(h, "w1")
    print("take back", s["report"])
    assert (s["status"], s["reason"]) == ("interrupted", "take_back"), s
    assert 0 < s["report"]["waited"] < 3000 and s["report"]["condition_met"] is False
    assert poll(h)["state"] == "take_back"


def test_wait_bad_args_change_nothing(h):
    setup(h)
    tick = poll(h)["tick"]
    for args in ({}, {"ticks": 0}, {"ticks": 36001},
                 {"until": {"entity_status": {"unit_number": 999999, "status": "working"}}},
                 {"until": {"research_done": True}},  # nothing being researched on a fresh map
                 {"until": {"item_count": {"name": "no-such-item", "count": 1}}}):
        r = h.rcon("ap_act", {"command_id": "bad", "kind": "wait", "args": args})
        assert r["ok"] is False and r["error"] == "bad_args", (args, r)
    p = poll(h)
    assert p["tick"] == tick and p["paused"] is True


# ------------------------------------------------------------------ ap_entity

def test_entity_burner_drill(h):
    setup(h, ORE[0] - 4, ORE[1] - 3, burner_mining_drill=1)
    unit = build(h, "d", "burner-mining-drill", ORE[0], ORE[1], "east")
    e = rcon_ok(h, "ap_entity", {"unit_number": unit})
    print("drill before", e)
    assert e["type"] == "mining-drill" and e["direction"] == "east"
    assert e["entity_status"] == "no_fuel"
    assert e["inventories"] == {}
    rcon_ok(h, "dev_insert", {"unit_number": unit, "items": {"coal": 3}})
    act(h, "w1", "wait", {"until": {"entity_status": {"unit_number": unit, "status": "working"}},
                          "max_ticks": 120})
    s = wait_end(h, "w1")
    print("wait working", s["report"])
    assert s["status"] == "finished" and s["report"]["condition_met"] is True
    e = rcon_ok(h, "ap_entity", {"x": ORE[0], "y": ORE[1], "name": "burner-mining-drill"})
    print("drill after", e)
    assert e["unit_number"] == unit and e["entity_status"] == "working"
    assert e["inventories"]["fuel"]["coal"] == 2  # one is burning
    assert e["burner"]["burning"] == "coal" and e["burner"]["remaining_mj"] > 0
    # drops just past its east edge (measured 2.1.25: (x + 1.3, y - 0.35))
    assert abs(e["drop_position"]["x"] - (ORE[0] + 1.3)) < 0.05
    assert abs(e["drop_position"]["y"] - (ORE[1] - 0.35)) < 0.05
    assert e["mining_target"]["name"] == "iron-ore"


def test_entity_far_and_unknown(h):
    setup(h, stone_furnace=1)
    unit = build(h, "f", "stone-furnace", 3, 0)
    teleport(h, 80, 0)
    r = h.rcon("ap_entity", {"unit_number": unit})
    assert r["ok"] is False and r["error"] == "bad_args" and "64" in r["detail"], r
    r = h.rcon("ap_entity", {"unit_number": 999999})
    assert r["ok"] is False and r["error"] == "bad_args"


# ------------------------------------------------------------------ ap_data

def test_data_recipe_iron_gear_wheel(h):
    setup(h)
    r = rcon_ok(h, "ap_data", {"recipe": "iron-gear-wheel"})
    print("gear", r)
    assert r["seconds"] == 0.5 and r["enabled"] is True and r["hand_craftable"] is True
    assert r["ingredients"] == [{"type": "item", "name": "iron-plate", "amount": 2}]
    assert [(p["name"], p["amount"]) for p in r["products"]] == [("iron-gear-wheel", 1)]
    assert "assembling-machine-1" in r["made_in"]
    r = rcon_ok(h, "ap_data", {"recipe": "iron-plate"})
    print("plate", r)
    assert r["seconds"] == 3.2 and r["hand_craftable"] is False
    assert "stone-furnace" in r["made_in"]


DIRECTIONS = ("north", "east", "south", "west")


def offset(e, key):
    return {k: round(e[key][k] - e["position"][k], 2) for k in ("x", "y")}


def test_data_offsets_match_placed_entities_in_every_direction(h):
    """data's drop_offset / pickup_offset per direction (relative to the entity's centre) are
    where a placed drill or inserter facing that way really drops and picks up."""
    start, goal = open_ground(h)
    stock(h, inserter=4, long_handed_inserter=4, burner_mining_drill=4)
    start_run(h)
    step = 1 if goal["x"] > start["x"] else -1
    n = 0
    for row, name in enumerate(("inserter", "long-handed-inserter")):
        d = rcon_ok(h, "ap_data", {"entity": name})
        print(name, d["pickup_offset"], d["drop_offset"])
        for k, direction in enumerate(DIRECTIONS):
            n += 1
            unit = build(h, f"o{n}", name, start["x"] + step * 2 * (k + 1),
                         start["y"] + (3 if row == 0 else -3), direction)
            e = rcon_ok(h, "ap_entity", {"unit_number": unit})
            assert e["direction"] == direction
            assert offset(e, "drop_position") == d["drop_offset"][direction], (name, direction, e)
            assert offset(e, "pickup_position") == d["pickup_offset"][direction], \
                (name, direction, e)
    end_any_run(h)
    h.rcon("dev_remove", {"unit_numbers": h.built})
    h.built.clear()
    teleport(h, ORE[0], ORE[1] - 4)
    start_run(h)
    d = rcon_ok(h, "ap_data", {"entity": "burner-mining-drill"})
    for direction in DIRECTIONS:
        n += 1
        unit = build(h, f"o{n}", "burner-mining-drill", ORE[0], ORE[1], direction)
        e = rcon_ok(h, "ap_entity", {"unit_number": unit})
        assert offset(e, "drop_position") == d["drop_offset"][direction], (direction, e)
        h.rcon("dev_remove", {"unit_numbers": h.built})
        h.built.clear()


def test_data_entity_item_technology(h):
    setup(h)
    r = rcon_ok(h, "ap_data", {"entity": "pipe-to-ground"})
    print("ptg", r)
    assert r["max_underground_distance"] == 10 and r["size"] == [1, 1]
    r = rcon_ok(h, "ap_data", {"entity": "burner-mining-drill"})
    print("drill", r)
    assert r["size"] == [2, 2] and r["mining_speed"] == 0.25 and r["energy_source"] == "burner"
    assert r["fuel_categories"] == ["chemical"]
    assert r["drop_offset"]["north"] == {"x": -0.35, "y": -1.3}
    r = rcon_ok(h, "ap_data", {"entity": "stone-furnace"})
    print("furnace", r)
    assert r["crafting_speed"] == 1 and r["crafting_categories"] == ["smelting"]
    r = rcon_ok(h, "ap_data", {"entity": "small-electric-pole"})
    assert r["wire_reach"] == 7.5 and r["supply_area_distance"] == 2.5
    r = rcon_ok(h, "ap_data", {"entity": "underground-belt"})
    assert r["max_underground_distance"] == 5
    r = rcon_ok(h, "ap_data", {"item": "coal"})
    print("coal", r)
    assert r["stack_size"] == 50 and r["fuel_value_mj"] == 4
    assert r["fuel_categories"] == ["chemical"]
    r = rcon_ok(h, "ap_data", {"item": "iron-plate"})
    assert "iron-plate" in r["made_by"]
    assert all("recycling" not in n for n in r["made_by"])  # hidden recipes left out
    r = rcon_ok(h, "ap_data", {"technology": "automation"})
    assert "assembling-machine-1" in r["unlocks"]
    r = h.rcon("ap_data", {"recipe": "no-such-recipe"})
    assert r["ok"] is False and r["error"] == "bad_args"
