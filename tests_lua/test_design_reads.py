"""Facts for designing (tool gaps, gap 3): ap_world_context (what the force's own belts carry and
how its poles are powered, for plan_check's world context), ap_can_place (the game's manual
placement check at many positions, as the cursor's ghost shows it) and ap_ore_tiles (one
resource's tiles in an area, as run-length rows). All three read only, and only what the map
shows: the cheats (nothing about uncharted land leaks) are in test_honesty_suite.py."""
import json

import pytest

from test_observe import SCALE_HELPERS


@pytest.fixture
def srt(rt):
    rt.lua.execute(SCALE_HELPERS)
    return rt


def g(rt):
    return rt.lua.globals()


def lt(rt, v):
    return rt.lua.table_from(v)


def neutral(rt):
    return rt.lua.table_from({"name": "neutral"})


def other_force(rt):
    return rt.lua.table_from({"name": "other"})


def hide(rt, *chunks):
    for cx, cy in chunks:
        rt.world.uncharted[f"{cx},{cy}"] = True


def ore(rt, x, y, amount=100, name="iron-ore"):
    return rt.add_entity(name=name, type="resource", x=x + 0.5, y=y + 0.5, amount=amount,
                         half=0.5, force=neutral(rt))


# ------------------------------------------------------------------ ap_world_context

def test_world_context_lists_own_belts_with_items_and_poles_with_their_network(srt):
    rt = srt
    g(rt).belt(1, 4.5, 2.5, "east", lt(rt, {"coal": 3}), lt(rt, {}))
    g(rt).belt(2, 5.5, 2.5, "east", lt(rt, {}), lt(rt, {}))  # empty: counted only
    other = g(rt).belt(3, 6.5, 2.5, "east", lt(rt, {"coal": 9}), lt(rt, {}))
    other.force = other_force(rt)                              # not the force's: not listed
    g(rt).belt(4, 70.5, 2.5, "east", lt(rt, {"coal": 1}), lt(rt, {}))  # outside the area
    g(rt).pole(10, 8.5, 8.5, 7, lt(rt, {"maximum_production": 15000, "accumulator_energy": 0,
                                        "accumulator_capacity": 0}))
    g(rt).pole(11, 9.5, 8.5, 7, lt(rt, {"maximum_production": 15000}))
    g(rt).pole(12, 20.5, 8.5, 8, lt(rt, {"maximum_production": 0, "accumulator_energy": 0,
                                         "accumulator_capacity": 5e6}))
    r = rt.invoke("ap_world_context", {"x1": 0, "y1": 0, "x2": 64, "y2": 64})
    assert r["ok"] is True, r
    assert r["belts"] == [{"name": "transport-belt", "x": 4.5, "y": 2.5,
                           "items": {"left": {"coal": 3}, "right": {}}}]
    assert r["belts_total"] == 1 and r["belts_empty"] == 1
    assert [(p["x"], p["network"]) for p in r["poles"]] == [(8.5, 7), (9.5, 7), (20.5, 8)]
    assert r["networks"] == [
        {"network": 7, "production_max_w": 900000, "powered": True},
        {"network": 8, "production_max_w": 0, "accumulator_mj": 0, "powered": False}]


def test_world_context_bad_args_and_cap(rt):
    for args in ({"x1": 0, "y1": 0, "x2": 65, "y2": 10}, {"x1": 0.5, "y1": 0, "x2": 8, "y2": 8},
                 {"x1": 0, "y1": 0}):
        r = rt.invoke("ap_world_context", args)
        assert r["ok"] is False and r["error"] == "bad_args", r


# ------------------------------------------------------------------ ap_can_place

def test_can_place_ok_snapped_and_refusals_name_what_is_in_the_way(rt):
    rt.add_entity(name="wooden-chest", type="container", x=10.5, y=10.5, unit_number=5,
                  half=0.35)
    rt.add_entity(name="tree-01", type="tree", x=12.5, y=10.5, half=0.4, force=neutral(rt))
    rt.world.water["14,10"] = True
    rt.world.tiles["14,10"] = "water"
    before = len(rt.world.entities)
    r = rt.invoke("ap_can_place", {"name": "wooden-chest",
                                   "positions": [[5.2, 5.7], [10.5, 10.5], [12.5, 10.5],
                                                 [14.5, 10.5]]})
    assert r["ok"] is True, r
    assert r["name"] == "wooden-chest" and r["direction"] == "north"
    assert r["placeable"] == [[5.5, 5.5]]                     # snapped as the game snaps a 1x1
    by = {(f["x"], f["y"]): f for f in r["refused"]}
    assert by[(10.5, 10.5)] == {"x": 10.5, "y": 10.5, "reason": "collides_with_entity",
                                "with": "wooden-chest", "at": {"x": 10.5, "y": 10.5}}
    assert by[(12.5, 10.5)]["reason"] == "collides_with_world"
    assert by[(12.5, 10.5)]["with"] == "tree-01"
    assert by[(14.5, 10.5)] == {"x": 14.5, "y": 10.5, "reason": "collides_with_world",
                                "with": "water"}
    assert r["counts"] == {"ok": 1, "refused": 3, "uncharted": 0}
    # the game's own manual check, once per position, and nothing changed
    checks = rt.world.place_checks
    assert len(checks) == 4
    assert all(checks[i].build_check_type == rt.lua.globals().defines.build_check_type.manual
               for i in range(1, 5))
    assert len(rt.world.entities) == before and rt.game.tick_paused is True


def test_can_place_drill_needs_ore_and_pump_needs_shore(rt):
    rt.world.cannot_place = True
    r = rt.invoke("ap_can_place", {"name": "burner-mining-drill", "direction": "east",
                                   "positions": [[20, 20]]})
    assert r["refused"] == [{"x": 20, "y": 20, "reason": "needs_ore"}], r
    assert r["direction"] == "east"
    ore(rt, 19, 19)
    r = rt.invoke("ap_can_place", {"name": "burner-mining-drill", "positions": [[20, 20]]})
    assert r["refused"][0]["reason"] != "needs_ore"
    r = rt.invoke("ap_can_place", {"name": "offshore-pump", "positions": [[30.5, 30.5]]})
    assert r["refused"] == [{"x": 30.5, "y": 30.5, "reason": "needs_shore"}]


def test_can_place_uncharted_is_not_checked(rt):
    hide(rt, (1, 0))
    r = rt.invoke("ap_can_place", {"name": "wooden-chest",
                                   "positions": [[40.5, 5.5], [31.5, 5.5], [20.5, 5.5]]})
    # 31.5: one tile around its box reaches chunk (1, 0)
    assert [f["reason"] for f in r["refused"]] == ["uncharted", "uncharted"]
    assert r["placeable"] == [[20.5, 5.5]] and r["counts"]["uncharted"] == 2
    assert len(rt.world.place_checks) == 1


@pytest.mark.parametrize("args, says", [
    ({"name": "no-such-thing", "positions": [[1, 1]]}, "entity name"),
    ({"name": "wooden-chest", "positions": []}, "1 to 200"),
    ({"name": "wooden-chest", "positions": [[1, 1]] * 201}, "1 to 200"),
    ({"name": "wooden-chest", "positions": [[1, "2"]]}, "positions[1]"),
    ({"name": "wooden-chest", "positions": [[1, 1]], "direction": "up"}, "direction"),
])
def test_can_place_bad_args(rt, args, says):
    r = rt.invoke("ap_can_place", args)
    assert r["ok"] is False and r["error"] == "bad_args" and says in r["detail"], r


# ------------------------------------------------------------------ ap_ore_tiles

def test_ore_tiles_rows_runs_and_amounts(rt):
    for x in (2, 3, 4, 7):
        ore(rt, x, 1, amount=100)
    ore(rt, 3, 2, amount=400)
    ore(rt, 50, 1, amount=999)  # outside the area
    r = rt.invoke("ap_ore_tiles", {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 32,
                                   "y2": 32})
    assert r["ok"] is True, r
    assert r["rows"] == [[1, 2, 3, 7, 1], [2, 3, 1]]
    assert r["tiles"] == 5
    assert r["amount"] == {"total": 800, "min": 100, "max": 400, "mean": 160}
    assert r["charted_chunks"] == 1 and r["uncharted_chunks"] == 0
    assert "truncated" not in r


def test_ore_tiles_cut_past_the_byte_cap_say_where_to_go_on(rt):
    for y in range(0, 200):
        for x in range(0, 120, 2):  # a run every other tile: many runs per row
            ore(rt, x, y)
    r = rt.invoke("ap_ore_tiles", {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 128,
                                   "y2": 200})
    assert r["truncated"] is True and r["rows_total"] == 200
    assert len(r["rows"]) == r["rows_listed"] < 200
    assert r["next_y1"] == r["rows_listed"]
    assert r["tiles"] == 200 * 60  # the totals count the whole area
    assert len(json.dumps(r, separators=(",", ":"))) < 8200


@pytest.mark.parametrize("args", [
    {"resource": "wooden-chest", "x1": 0, "y1": 0, "x2": 8, "y2": 8},
    {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 257, "y2": 8},
    {"resource": "iron-ore", "x1": 0.5, "y1": 0, "x2": 8, "y2": 8},
])
def test_ore_tiles_bad_args(rt, args):
    r = rt.invoke("ap_ore_tiles", args)
    assert r["ok"] is False and r["error"] == "bad_args", r
