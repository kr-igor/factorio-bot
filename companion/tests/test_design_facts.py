"""Facts for designing (tool gaps, gap 3): plan_check {context: "world"} (the checker reads what
the force's own buildings around the plan carry and how their networks are powered), can_place
(the game's manual placement check at many positions) and map {ore_tiles} (one resource's tiles
in an area). Validator units over hand-made worlds, then the tools over FakeGame. Plans here are
test-author fixtures; Claude never sees them."""
import copy
from pathlib import Path

import pytest

from autopilot.planning import validate as v
from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def E(name, x, y, d=None, **kw):
    e = {"name": name, "x": x, "y": y, **kw}
    if d:
        e["direction"] = d
    return e


def codes(rep):
    return set(rep["counts"])


def W(name, typ, x, y, d=None):
    e = {"name": name, "type": typ, "x": x, "y": y}
    if d:
        e["direction"] = d
    return e


# The world: a pole at (2.5, -0.5) and a belt running south at x 4.5 (it carries coal when the
# context says so). The plan: an assembler in the pole's supply area, an electric inserter (in it
# too) taking from the belt into a stone furnace.
WORLD = {"water": {}, "resources": {}, "obstacles": {}, "cliffs": [], "uncharted": [],
         "entities": [W("small-electric-pole", "electric-pole", 2.5, -0.5),
                      *[W("transport-belt", "transport-belt", 4.5, y + 0.5, "south")
                        for y in range(-3, 4)]]}
PLAN = {"entities": [E("assembling-machine-1", -0.5, -1.5), E("inserter", 3.5, 1.5, "east"),
                     E("stone-furnace", 2, 2)]}


def context(coal=True, powered=True):
    belts = [{"name": "transport-belt", "x": 4.5, "y": y + 0.5,
              "items": {"left": {"coal": 2} if coal else {"iron-ore": 2}, "right": {}}}
             for y in range(-3, 4)]
    return {"belts": belts, "poles": [{"name": "small-electric-pole", "x": 2.5, "y": -0.5,
                                       "network": 4}],
            "networks": [{"network": 4, "production_max_w": 900000 if powered else 0,
                          "powered": powered}]}


def with_context(**kw):
    w = copy.deepcopy(WORLD)
    w["context"] = context(**kw)
    return w


# ------------------------------------------------------------------ the validator

def test_plan_beside_a_pole_and_a_coal_belt_is_clean_with_context_only(gd):
    default = v.validate(gd, PLAN, WORLD)
    # the world's pole powers the plan either way (the default counts world buildings)
    assert "no_power" not in codes(default)
    assert "burner_no_fuel" in codes(default) and default["ok"] is False
    msg = next(f["msg"] for f in default["errors"] if f["code"] == "burner_no_fuel")
    assert "context" in msg and "world" in msg
    ctx = v.validate(gd, PLAN, with_context())
    assert ctx["ok"] is True and ctx["errors"] == [], ctx["errors"]
    assert ctx["stats"]["burners"]["fuel_on_belt"] == 1
    assert ctx["stats"]["world"]["context"] == {"belts_with_items": 7, "poles": 1,
                                                "networks_powered": 1, "networks_unpowered": 0}


def test_context_belt_without_fuel_names_what_is_on_it(gd):
    r = v.validate(gd, PLAN, with_context(coal=False))
    f = next(f for f in r["errors"] if f["code"] == "burner_no_fuel")
    assert "iron-ore" in f["msg"] and "now" in f["msg"]


def test_context_unpowered_network_warns_and_is_no_source(gd):
    r = v.validate(gd, PLAN, with_context(powered=False))
    assert "world_network_unpowered" in codes(r) and "no_power" not in codes(r)
    # a plan pole wired to the dead network: no source
    plan = {"entities": PLAN["entities"] + [E("small-electric-pole", 6.5, -1.5)]}
    r = v.validate(gd, plan, with_context(powered=False))
    assert "power_no_source" in codes(r)
    r = v.validate(gd, plan, with_context(powered=True))
    assert "power_no_source" not in codes(r)
    # unknown power state (no networks read): counted as a source, as without context
    w = with_context()
    w["context"]["networks"] = []
    assert "world_network_unpowered" not in codes(v.validate(gd, plan, w))


def test_errors_that_remain_name_what_is_missing(gd):
    far = {"entities": [E("assembling-machine-1", 14.5, 0.5), E("stone-furnace", 20, 0)]}
    r = v.validate(gd, far, with_context())
    by = {f["code"]: f["msg"] for f in r["errors"]}
    assert "Nearest pole: small-electric-pole (in the world) at (2.5, -0.5)" in by["no_power"]
    assert "Nearest belt of yours carrying a fuel it burns (coal)" in by["burner_not_fed"]
    # without context the messages stay as they are
    r = v.validate(gd, far, WORLD)
    assert all("Nearest" not in f["msg"] for f in r["errors"])
    # nothing to name
    bare = copy.deepcopy(WORLD)
    bare["entities"] = []
    bare["context"] = {"belts": [], "poles": [], "networks": []}
    by = {f["code"]: f["msg"] for f in v.validate(gd, far, bare)["errors"]}
    assert "No pole of yours" in by["no_power"] and "No belt of yours" in by["burner_not_fed"]


def test_world_belt_running_into_the_plan_carries_its_items_in(gd):
    # the plan's belt continues the world's belt southwards; a burner inserter takes from it
    plan = {"entities": [*[E("transport-belt", 4.5, y + 0.5, "south") for y in range(4, 7)],
                         E("burner-inserter", 5.5, 5.5, "west"), E("stone-furnace", 7, 6)]}
    plain = v.validate(gd, plan, WORLD)
    assert "fuel_lane_unknown" in codes(plain) or "burner_no_fuel" in codes(plain)
    r = v.validate(gd, plan, with_context())
    assert not codes(r) & {"burner_no_fuel", "fuel_lane_unknown", "burner_not_fed"}, r["counts"]
    # Claude's own input on that tile keeps Claude's entry
    r = v.validate(gd, plan, with_context(), {"4.5,4.5": {"iron-ore": 1}})
    assert "burner_no_fuel" in codes(r) or "fuel_lane_unknown" in codes(r) or \
        r["stats"]["burners"]["fuel_on_belt"] < 2


def test_world_inserter_feeding_a_plan_burner_from_a_coal_belt(gd):
    w = with_context()
    w["entities"].append(W("burner-inserter", "inserter", 5.5, 0.5, "west"))
    plan = {"entities": [E("stone-furnace", 7, 1)]}
    assert "fuel_lane_unknown" in codes(v.validate(gd, plan, WORLD | {
        "entities": w["entities"]}))
    r = v.validate(gd, plan, w)
    assert r["stats"]["burners"]["fuel_on_belt"] == 1 and "fuel_lane_unknown" not in codes(r)


def test_context_pole_beyond_the_ground_joins_the_network(gd):
    # a plan pole 25 tiles from a big pole that stands outside the ground's area: wired
    plan = {"entities": [E("big-electric-pole", 41, 1), E("assembling-machine-1", 44.5, 0.5)]}
    w = copy.deepcopy(WORLD)
    w["entities"] = []
    alone = v.validate(gd, plan, w)
    assert "power_no_source" in codes(alone)
    w["context"] = {"belts": [], "poles": [{"name": "big-electric-pole", "x": 16, "y": 1,
                                            "network": 9}],
                    "networks": [{"network": 9, "powered": True}]}
    assert "power_no_source" not in codes(v.validate(gd, plan, w))
    w["context"]["networks"][0]["powered"] = False
    assert "power_no_source" in codes(v.validate(gd, plan, w))


def test_context_reads_only_the_forces_own_buildings(gd):
    w = with_context()
    for e in w["entities"]:
        if e["type"] == "transport-belt":
            e["force"] = "other"  # someone else's belt: no items read for it
    r = v.validate(gd, PLAN, w)
    assert r["stats"]["world"]["context"]["belts_with_items"] == 0


# ------------------------------------------------------------------ plan_check over FakeGame

def _tiles(area):
    ents = [e for e in WORLD["entities"]
            if area["x1"] <= e["x"] < area["x2"] and area["y1"] <= e["y"] < area["y2"]]
    return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {}, "entities": ents or {}}


async def test_plan_check_context_world_reads_the_world_context(tools, fake_game):
    fake_game.tiles_fn = _tiles
    ctx = context()
    seen = []

    def wc(area):
        seen.append(area)
        belts = [b for b in ctx["belts"]
                 if area["x1"] <= b["x"] < area["x2"] and area["y1"] <= b["y"] < area["y2"]]
        return {"belts": belts or {}, "belts_empty": 0, "poles": ctx["poles"],
                "networks": ctx["networks"]}
    fake_game.world_context_fn = wc
    r = await tools.call("plan_check", {"plan": PLAN})
    assert r["status"] == "ok" and r["ok"] is False and seen == []
    r = await tools.call("plan_check", {"plan": PLAN, "context": "world"})
    assert r["status"] == "ok" and r["ok"] is True, r
    # the ground's box widened to 30 tiles around the plan, in blocks of 64
    assert seen[0] == {"x1": -32, "y1": -33, "x2": 32, "y2": 31} and len(seen) == 4
    assert r["stats"]["world"]["context"]["belts_with_items"] == 7


async def test_world_context_is_asked_in_blocks_and_merged(game, fake_game, live_run):
    calls = []

    def wc(area):
        calls.append(area)
        return {"belts": [{"name": "transport-belt", "x": 1.5, "y": 1.5,
                           "items": {"left": {"coal": 1}, "right": {}}}], "belts_empty": 2,
                "poles": {}, "networks": [{"network": 1, "powered": True}],
                "truncated": len(calls) == 2}
    fake_game.world_context_fn = wc
    out = await game.world_context(0, 0, 100, 70)
    assert len(calls) == 4 and calls[0] == {"x1": 0, "y1": 0, "x2": 64, "y2": 64}
    assert len(out["belts"]) == 1 and out["belts_empty"] == 8
    assert out["networks"] == [{"network": 1, "powered": True}] and out["truncated"] is True


@pytest.mark.parametrize("ctx", ["plan", "World", 1, True])
async def test_plan_check_bad_context(tools, ctx):
    r = await tools.call("plan_check", {"plan": PLAN, "context": ctx})
    assert r["status"] == "error" and r["reason"] == "bad_args" and "context" in r["detail"]


# ------------------------------------------------------------------ can_place

async def test_can_place_passes_positions_and_returns_the_verdicts(tools, fake_game):
    fake_game.refused[(3.5, 0.5)] = {"reason": "collides_with_entity", "with": "stone-furnace",
                                     "at": {"x": 3, "y": 0}}
    fake_game.refused[(40.5, 0.5)] = {"reason": "uncharted"}
    r = await tools.call("can_place", {"name": "wooden-chest", "direction": "east",
                                       "positions": [[1.2, 2.7], [3.5, 0.5], [40, 0]]})
    assert r["status"] == "ok", r
    assert r["placeable"] == [[1.5, 2.5]]
    assert [f["reason"] for f in r["refused"]] == ["collides_with_entity", "uncharted"]
    assert r["refused"][0] == {"reason": "collides_with_entity", "with": "stone-furnace",
                               "at": [[3.5, 0.5, 3, 0]]}  # the blocker stands elsewhere
    assert r["refused"][1] == {"reason": "uncharted", "at": [[40.5, 0.5]]}
    assert r["counts"] == {"ok": 1, "refused": 1, "uncharted": 1}
    assert fake_game.can_place_calls[-1] == {"name": "wooden-chest", "direction": "east",
                                             "positions": [[1.2, 2.7], [3.5, 0.5], [40, 0]]}
    fake_game.refused.clear()
    fake_game.refused[(1.5, 2.5)] = {"reason": "needs_ore"}
    r = await tools.call("can_place", {"name": "wooden-chest", "positions": [[1, 2]]})
    assert r["placeable"] == [] and r["refused"][0]["reason"] == "needs_ore"


@pytest.mark.parametrize("args, says", [
    ({"positions": [[1, 2]]}, "name"),
    ({"name": "Wooden Chest", "positions": [[1, 2]]}, "name"),
    ({"name": "wooden-chest"}, "positions"),
    ({"name": "wooden-chest", "positions": []}, "positions"),
    ({"name": "wooden-chest", "positions": [[1, 2]] * 201}, "positions"),
    ({"name": "wooden-chest", "positions": [[1, "2"]]}, "positions[1]"),
    ({"name": "wooden-chest", "positions": [[1, 2, 3]]}, "positions[1]"),
    ({"name": "wooden-chest", "positions": [{"x": 1, "y": 2}]}, "positions[1]"),
    ({"name": "wooden-chest", "positions": [[1, 2]], "direction": "up"}, "direction"),
])
async def test_can_place_bad_args_never_reach_the_game(tools, fake_game, args, says):
    r = await tools.call("can_place", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and says in r["detail"], r
    assert fake_game.can_place_calls == []


# ------------------------------------------------------------------ map ore_tiles

def _ore(fake_game, x, y, amount=100, name="iron-ore"):
    fake_game.entities.append({"name": name, "type": "resource", "amount": amount,
                               "position": {"x": x + 0.5, "y": y + 0.5}})


async def test_map_ore_tiles_rows_and_amounts(tools, fake_game):
    for x in (2, 3, 4, 7):
        _ore(fake_game, x, 1)
    _ore(fake_game, 3, 2, amount=400)
    _ore(fake_game, 40, 1, amount=999)            # in an uncharted chunk
    _ore(fake_game, 5, 5, name="copper-ore")
    fake_game.uncharted_chunks.add((1, 0))
    r = await tools.call("map", {"ore_tiles": {"resource": "iron-ore", "x1": 0, "y1": 0,
                                               "x2": 64, "y2": 32}})
    assert r["status"] == "ok", r
    assert r["rows"] == [[1, 2, 3, 7, 1], [2, 3, 1]]
    assert r["tiles"] == 5 and r["amount"]["total"] == 800 and r["amount"]["max"] == 400
    assert r["uncharted"] == [[1, 0]] and r["uncharted_chunks"] == 1
    assert "999" not in str(r)
    assert fake_game.map_calls == []  # not the patch view


@pytest.mark.parametrize("args, says", [
    ({"ore_tiles": {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 8}}, "ore_tiles must be"),
    ({"ore_tiles": "iron-ore"}, "ore_tiles must be"),
    ({"ore_tiles": {"resource": "Iron", "x1": 0, "y1": 0, "x2": 8, "y2": 8}}, "resource"),
    ({"ore_tiles": {"resource": "iron-ore", "x1": 0.5, "y1": 0, "x2": 8, "y2": 8}}, "whole"),
    ({"ore_tiles": {"resource": "iron-ore", "x1": 8, "y1": 0, "x2": 0, "y2": 8}}, "greater"),
    ({"ore_tiles": {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 257, "y2": 8}}, "256"),
    ({"ore_tiles": {"resource": "iron-ore", "x1": 0, "y1": 0, "x2": 8, "y2": 8},
      "radius": 10}, "alone"),
])
async def test_map_ore_tiles_bad_args(tools, fake_game, args, says):
    r = await tools.call("map", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and says in r["detail"], r
