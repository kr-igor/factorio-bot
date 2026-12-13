"""planning/flow.py: the steady-state rate estimate of a plan. Hand-written fixtures (Claude never
sees them) with the measured numbers of the green-science plan's Task 1: inserter throughputs
(chest 0.86, belt 0.91 for an inserter; fast 2.73 from a belt), 7.5 items/s per belt lane, the
stone furnace's 0.3125 plates/s, a drill's 0.5 ore/s. Also the validator's fuel-lane check (it
uses flow's item tracing) and the plan_rates MCP tool."""
import json
from pathlib import Path

import pytest

from autopilot.planning import flow
from autopilot.planning import geometry as g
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


def _size(x) -> int:
    return len(json.dumps(x, separators=(",", ":")))


def machine(r, ref):
    return next(m for m in r["machines"] if m["ref"] == ref)


def lane(r, run_start, which):
    return next(b for b in r["belts"] if b["run"].startswith(run_start) and b["lane"] == which)


# A chest -> inserter -> assembling machine 2 on gears -> inserter -> chest.
GEARS = {"entities": [
    E("wooden-chest", 0.5, 0.5), E("inserter", 0.5, 1.5, "north"),
    E("assembling-machine-2", 0.5, 3.5, recipe="iron-gear-wheel"),
    E("inserter", 0.5, 5.5, "north"), E("wooden-chest", 0.5, 6.5)]}


def test_one_assembler_fed_3_plates_through_one_inserter_is_inserter_limited(gd):
    r = flow.estimate(gd, GEARS, {"entities[1]": {"iron-plate": 3}})
    assert r["outputs"] == {"iron-gear-wheel": 0.43}  # 0.86 plates/s (measured) / 2
    m = machine(r, "entities[3]")
    assert m["recipe"] == "iron-gear-wheel" and m["max_per_s"] == 1.5  # 0.75 / 0.5 s
    assert m["limited_by"] == "input" and m["utilisation"] == pytest.approx(0.43 / 1.5, abs=1e-3)
    assert m["cause"] == {"ref": "entities[2]", "name": "inserter",
                          "why": "moves 0.86/s, its measured cap"}
    assert r["bottlenecks"][0]["ref"] == "entities[2]"
    assert r["bottlenecks"][0]["limits"] == ["entities[3]"]
    assert r["inputs"][0]["drawn"] == {"iron-plate": 0.86}
    assert r["inserters_at_cap"] == [{"ref": "entities[2]", "name": "inserter", "per_s": 0.86,
                                      "cap": 0.86}]
    assert r["stats"]["converged"] is True


def test_from_a_belt_the_inserter_moves_the_belt_number(gd):
    plan = {"entities": [*[E("transport-belt", x + 0.5, 0.5, "east") for x in range(3)],
                         E("inserter", 2.5, 1.5, "north"),
                         E("assembling-machine-2", 2.5, 3.5, recipe="iron-gear-wheel"),
                         E("inserter", 2.5, 5.5, "north"), E("wooden-chest", 2.5, 6.5)]}
    r = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 3}})
    assert r["outputs"]["iron-gear-wheel"] == pytest.approx(0.91 / 2)
    fast = {"entities": [{**e, "name": "fast-inserter"} if e["name"] == "inserter" else e
                         for e in plan["entities"]]}
    r = flow.estimate(gd, fast, {"0.5,0.5": {"iron-plate": 3}})
    # a fast inserter takes 2.73/s from the belt; out, 1.365 gears/s within its 2.5 cap
    assert r["outputs"]["iron-gear-wheel"] == pytest.approx(2.73 / 2)


def test_the_machine_at_full_speed_when_fed_enough(gd):
    plan = {"entities": [*GEARS["entities"][:2], E("inserter", 1.5, 1.5, "north"),
                         E("wooden-chest", 1.5, 0.5), *GEARS["entities"][2:]]}
    # two chest inserters 1.72 plates/s: 0.86 gears/s; out: one inserter at 0.86: both bind
    r = flow.estimate(gd, plan, {"1": {"iron-plate": 50}, "4": {"iron-plate": 50}})
    assert r["outputs"]["iron-gear-wheel"] == pytest.approx(0.86)
    m = machine(r, "entities[5]")
    assert m["limited_by"] == "output"  # what arrives follows what the machine takes
    assert m["cause"]["ref"] == "entities[6]"


def test_two_lanes_of_a_belt_are_counted_separately(gd):
    plan = {"entities": [E("transport-belt", x + 0.5, 0.5, "east") for x in range(6)]}
    r = flow.estimate(gd, plan, {"0.5,0.5": [{"iron-plate": 10, "lane": "left"},
                                             {"copper-plate": 4, "lane": "right"}]})
    assert r["outputs"] == {"copper-plate": 4.0, "iron-plate": 7.5}  # a lane carries 7.5/s
    assert lane(r, "entities[1]", "left")["load"] == 1.0
    assert lane(r, "entities[1]", "left")["items"] == {"iron-plate": 7.5}
    assert lane(r, "entities[1]", "right")["items"] == {"copper-plate": 4.0}
    assert r["belt_lanes_full"] == 1
    both = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 15}})
    assert both["outputs"] == {"iron-plate": 15.0}  # half on each lane by default


def test_inserters_drop_on_the_far_lane_and_pick_from_both(gd):
    # an inserter north of an east belt drops on its south half (the right lane), one south of
    # it on the north half (the left lane): ore and coal on separate lanes, as Task 1's furnace
    plan = {"entities": [E("wooden-chest", 0.5, 0.5), E("inserter", 0.5, 1.5, "north"),
                         E("wooden-chest", 1.5, 4.5), E("inserter", 1.5, 3.5, "south"),
                         *[E("transport-belt", x + 0.5, 2.5, "east") for x in range(5)],
                         E("inserter", 4.5, 1.5, "south"), E("stone-furnace", 5, 0),
                         E("inserter", 4.5, -1.5, "south"), E("wooden-chest", 4.5, -2.5)]}
    r = flow.estimate(gd, plan, {"1": {"iron-ore": 50}, "3": {"coal": 50}})
    assert lane(r, "entities[5]", "right")["items"] == {"iron-ore": 0.3125}
    assert lane(r, "entities[5]", "left")["items"] == {"coal": 0.0225}  # 90 kW / 4 MJ
    m = machine(r, "entities[11]")
    assert m["recipe"] == "iron-plate" and m.get("recipe_from_input") is True
    assert m["limited_by"] == "full_speed" and m["crafts_per_s"] == 0.3125  # measured
    assert r["outputs"] == {"iron-plate": 0.3125}
    assert r["bottlenecks"][0]["ref"] == "machines"


def test_a_side_load_puts_both_lanes_on_the_lane_on_its_side(gd):
    plan = {"entities": [E("transport-belt", -0.5, 1.5, "east"),
                         *[E("transport-belt", 0.5, y + 0.5, "south") for y in range(4)]]}
    r = flow.estimate(gd, plan, {"-0.5,1.5": {"iron-plate": 15},
                                 "0.5,0.5": {"copper-plate": 3, "lane": "left"}})
    # coming from the west onto a south belt: its right lane, 7.5 at most of the 15
    assert lane(r, "entities[2]", "right")["items"] == {"iron-plate": 7.5}
    assert lane(r, "entities[2]", "left")["items"] == {"copper-plate": 3.0}
    assert r["inputs"][0]["drawn"] == {"iron-plate": 7.5}


def test_items_on_the_belt_go_before_a_side_load(gd):
    plan = {"entities": [E("transport-belt", -0.5, 1.5, "east"),
                         *[E("transport-belt", 0.5, y + 0.5, "south") for y in range(4)]]}
    r = flow.estimate(gd, plan, {"-0.5,1.5": {"iron-plate": 15},
                                 "0.5,0.5": {"copper-plate": 6, "lane": "right"}})
    assert lane(r, "entities[2]", "right")["items"] == {"copper-plate": 6.0, "iron-plate": 1.5}


def test_a_splitter_shares_and_sends_all_where_one_side_is_blocked(gd):
    plan = {"entities": [E("transport-belt", 0.5, 0.5, "east"), E("splitter", 1.5, 1, "east"),
                         E("transport-belt", 2.5, 0.5, "east"),
                         E("transport-belt", 2.5, 1.5, "east")]}
    r = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 15}})
    assert [p["per_s"] for p in r["output_points"]] == [{"iron-plate": 7.5}] * 2
    blocked = {"entities": plan["entities"][:3] + [E("wooden-chest", 2.5, 1.5)]}
    r = flow.estimate(gd, blocked, {"0.5,0.5": {"iron-plate": 15}})
    assert r["outputs"] == {"iron-plate": 15.0} and r["output_points_count"] == 1


def test_an_underground_pair_carries_its_lanes(gd):
    plan = {"entities": [E("transport-belt", 0.5, 0.5, "east"),
                         E("underground-belt", 1.5, 0.5, "east"),
                         E("underground-belt", 5.5, 0.5, "east"),
                         E("transport-belt", 6.5, 0.5, "east")]}
    r = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 10, "lane": "left"}})
    assert r["outputs"] == {"iron-plate": 7.5}
    assert lane(r, "entities[1]", "left")["belts"] == 4  # one run through the pair


def test_a_lane_with_an_item_nothing_takes_clogs(gd):
    plan = {"entities": [*[E("transport-belt", x + 0.5, 0.5, "east") for x in range(4)],
                         E("inserter", 3.5, 1.5, "north"),
                         E("assembling-machine-2", 3.5, 3.5, recipe="iron-gear-wheel"),
                         E("inserter", 3.5, 5.5, "north"), E("wooden-chest", 3.5, 6.5)]}
    r = flow.estimate(gd, plan, {"0.5,0.5": [{"iron-plate": 7.5, "lane": "left"},
                                             {"coal": 7.5, "lane": "right"}]})
    assert r["warnings_count"] == {"lane_clogged": 1}
    assert lane(r, "entities[1]", "right")["clogged_with"] == "coal"
    assert r["outputs"] == {"iron-gear-wheel": 0.455}  # the plate lane still works
    mixed = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 3, "coal": 3, "lane": "left"}})
    assert mixed["outputs"] == {}  # coal stops the plates behind it


def test_a_burner_without_fuel_on_its_belt_stops(gd):
    plan = {"entities": [*[E("transport-belt", x + 0.5, 0.5, "east") for x in range(4)],
                         E("inserter", 3.5, 1.5, "north"), E("stone-furnace", 4, 3),
                         E("inserter", 3.5, 4.5, "north"), E("wooden-chest", 3.5, 5.5)]}
    ore = {"0.5,0.5": {"iron-ore": 7.5, "lane": "right"}}
    r = flow.estimate(gd, plan, ore)
    m = machine(r, "entities[6]")
    assert r["outputs"] == {} and m["limited_by"] == "fuel"
    assert m["cause"]["why"] == "no fuel reaches it"
    fuelled = flow.estimate(gd, plan, {"0.5,0.5": [{"iron-ore": 7.5, "lane": "right"},
                                                   {"coal": 1, "lane": "left"}]})
    assert fuelled["outputs"] == {"iron-plate": 0.3125}
    # a little fuel: the furnace runs as far as it lasts
    short = flow.estimate(gd, plan, {"0.5,0.5": [{"iron-ore": 7.5, "lane": "right"},
                                                 {"coal": 0.01125, "lane": "left"}]})
    assert short["outputs"]["iron-plate"] == pytest.approx(0.3125 / 2, abs=1e-4)
    assert machine(short, "entities[6]")["limited_by"] == "fuel"


def test_drills_mine_their_ore_onto_the_near_lane(gd):
    world = {"water": {}, "resources": {"iron-ore": [[-5, -5, 20, 20]]}, "obstacles": {},
             "cliffs": [], "entities": [], "uncharted": []}
    plan = {"entities": [E("electric-mining-drill", 1.5, 1.5, "north"),
                         E("electric-mining-drill", 1.5, -2.5, "south"),
                         *[E("transport-belt", x + 0.5, -0.5, "east") for x in range(4)]]}
    r = flow.estimate(gd, plan, None, world)
    assert r["outputs"] == {"iron-ore": 1.0}  # 0.5/s each (measured)
    assert lane(r, "entities[3]", "right")["items"] == {"iron-ore": 0.5}  # the south drill
    assert lane(r, "entities[3]", "left")["items"] == {"iron-ore": 0.5}
    unknown = flow.estimate(gd, plan)
    assert unknown["warnings_count"] == {"drill_ore_unknown": 2} and unknown["outputs"] == {}
    named = flow.estimate(gd, plan, {"1": {"copper-ore": 1}, "2": {"copper-ore": 1}})
    assert named["outputs"] == {"copper-ore": 1.0}
    burner = {"entities": [E("burner-mining-drill", 1, 1, "north"),
                           *[E("transport-belt", x + 0.5, -0.5, "east") for x in range(3)]]}
    b = flow.estimate(gd, burner, None, world)
    assert b["machines"][0]["limited_by"] == "fuel" and b["outputs"] == {}


def test_k_copies_on_one_15_per_s_trunk_starve_where_k_times_the_draw_passes_15(gd):
    # each copy: a fast inserter from the trunk into a gear assembler, emptied by an inserter
    # (0.86 gears/s at its cap): it draws 1.72 plates/s
    module = {"entities": [E("fast-inserter", 1.5, 1.5, "west"),
                           E("assembling-machine-2", 3.5, 1.5, recipe="iron-gear-wheel"),
                           E("inserter", 5.5, 1.5, "west"), E("wooden-chest", 6.5, 1.5)],
              "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 0.5},
                         "to": {"x": 0.5, "y": 2.5}, "direction": "south"}]}
    one = flow.estimate(gd, module, {"lines[1] tile 1": {"iron-plate": 15}})
    draw = 15 - one["outputs"]["iron-plate"]
    assert draw == pytest.approx(1.72)
    k = 12
    r = flow.estimate_tiled(gd, module, k, 0, 3, {"lines[1] tile 1": {"iron-plate": 15}})
    full = int(15 // draw)  # 8 copies full, the 9th short, then nothing
    assert r["tiled"]["first_short_copy"] == full + 1
    gears = [c["outputs"].get("iron-gear-wheel", 0) for c in r["copies"]]
    assert gears[:full] == [0.86] * full
    assert gears[full] == pytest.approx((15 - full * draw) / 2, abs=1e-3)
    assert gears[full + 1:] == [0] * (k - full - 1)
    assert r["outputs"] == {"iron-gear-wheel": pytest.approx(7.5)}  # the trunk, all of it
    why = r["tiled"]["why"]
    assert why["ref"] == "inputs[lines[1] tile 1]" and "15.0/s" in why["why"]
    # the later copies' trunk inputs are dropped: their belt is fed by the copy before
    assert len(r["inputs"]) == 1


def test_two_copies_with_their_own_chests_make_twice_as_much(gd):
    r1 = flow.estimate(gd, GEARS, {"1": {"iron-plate": 3}})
    r2 = flow.estimate_tiled(gd, GEARS, 2, 2, 0, {"1": {"iron-plate": 3}})
    assert r2["outputs"]["iron-gear-wheel"] == pytest.approx(2 * r1["outputs"]["iron-gear-wheel"])
    assert r2["tiled"]["first_short_copy"] is None
    assert [c["of_first"] for c in r2["copies"]] == [1.0, 1.0]
    assert len(r2["inputs"]) == 2  # each copy's chest restocked


def test_a_chain_of_machines_names_the_inserter_that_holds_both_back(gd):
    plan = {"entities": [
        E("wooden-chest", 0.5, 0.5), E("inserter", 0.5, 1.5, "north"),
        E("assembling-machine-2", 0.5, 3.5, recipe="iron-gear-wheel"),
        E("inserter", 2.5, 3.5, "west"),
        E("assembling-machine-2", 4.5, 3.5, recipe="transport-belt"),
        E("inserter", 4.5, 1.5, "north"), E("wooden-chest", 4.5, 0.5),
        E("inserter", 4.5, 5.5, "north"), E("wooden-chest", 4.5, 6.5)]}
    r = flow.estimate(gd, plan, {"1": {"iron-plate": 50}, "7": {"iron-plate": 50}})
    # 2 belts per craft: the output inserter's 0.86/s caps the belt machine at 0.43 crafts/s,
    # which then takes 0.43 gears/s of the gear machine
    assert r["outputs"] == {"transport-belt": 0.86}
    assert r["bottlenecks"][0]["ref"] == "entities[8]"
    assert set(r["bottlenecks"][0]["limits"]) == {"entities[3]", "entities[5]"}


def test_machines_without_a_recipe_and_unknown_names(gd):
    plan = {"entities": [E("assembling-machine-2", 0.5, 0.5)]}
    r = flow.estimate(gd, plan)
    assert r["machines"][0]["limited_by"] == "no_recipe"
    with pytest.raises(ValueError, match="no recipe named"):
        flow.estimate(gd, {"entities": [E("assembling-machine-2", 0.5, 0.5, recipe="nope")]})
    with pytest.raises(ValueError, match="can't craft"):
        flow.estimate(gd, {"entities": [E("assembling-machine-1", 0.5, 0.5,
                                          recipe="iron-plate")]})
    with pytest.raises(ValueError, match="takes no input"):
        flow.estimate(gd, GEARS, {"entities[3]": {"iron-plate": 1}})
    with pytest.raises(ValueError, match="nothing of the plan"):
        flow.estimate(gd, GEARS, {"40,40": {"iron-plate": 1}})
    with pytest.raises(ValueError, match="lane"):
        flow.estimate(gd, GEARS, {"1": {"iron-plate": 1, "lane": "middle"}})
    with pytest.raises(ValueError, match="no item"):
        flow.estimate(gd, GEARS, {"1": {"iron-plates": 1}})


def test_same_input_same_output_and_small_results(gd):
    inputs = {"1": {"iron-plate": 3}}
    assert flow.estimate(gd, GEARS, inputs) == flow.estimate(gd, GEARS, inputs)
    big = flow.estimate_tiled(gd, GEARS, 50, 2, 0, inputs)
    assert big["machines_count"] == 50 and len(big["machines"]) <= flow.MACHINES_CAP
    assert big["copies_count"] == 50 and len(big["copies"]) <= flow.COPIES_CAP
    from autopilot.tools import RESULT_BYTES, _fit_rates
    assert _size(_fit_rates(big)) <= RESULT_BYTES


# ------------------------------------------------------------------ the validator's fuel lanes

FURNACE_ROW = {"entities": [*[E("transport-belt", x + 0.5, 0.5, "east") for x in range(4)],
                            E("burner-inserter", 3.5, 1.5, "north"), E("stone-furnace", 4, 3)]}


def test_plan_check_says_whether_fuel_reaches_a_burner(gd):
    unknown = v.validate(gd, FURNACE_ROW)
    assert "fuel_lane_unknown" in unknown["counts"]
    no_fuel = v.validate(gd, FURNACE_ROW, inputs={"0.5,0.5": {"iron-ore": 7.5,
                                                              "lane": "right"}})
    assert no_fuel["ok"] is False and "burner_no_fuel" in no_fuel["counts"]
    refs = {f["ref"]: f for f in no_fuel["errors"] if f["code"] == "burner_no_fuel"}
    assert set(refs) == {"entities[5]", "entities[6]"}  # the furnace and its burner inserter
    assert "iron-ore" in refs["entities[6]"]["msg"]
    fuel = v.validate(gd, FURNACE_ROW, inputs={"0.5,0.5": [{"iron-ore": 7.5, "lane": "right"},
                                                           {"coal": 1, "lane": "left"}]})
    assert not {"burner_no_fuel", "fuel_lane_unknown"} & set(fuel["counts"])
    assert fuel["stats"]["burners"]["fuel_on_belt"] == 2  # the furnace and its inserter
    two = v.validate_tiling(gd, FURNACE_ROW, 0, 6,
                            inputs={"0.5,0.5": [{"iron-ore": 7.5, "lane": "right"},
                                                {"coal": 1, "lane": "left"}]})
    assert two["stats"]["burners"]["fuel_on_belt"] == 4


def test_fuel_from_a_drill_or_a_machine_is_known_without_inputs(gd):
    world = {"water": {}, "resources": {"coal": [[-5, -5, 20, 20]]}, "obstacles": {},
             "cliffs": [], "entities": [], "uncharted": []}
    plan = {"entities": [E("electric-mining-drill", 1.5, 1.5, "north"),
                         E("transport-belt", 0.5, -0.5, "east"),
                         E("transport-belt", 1.5, -0.5, "east"),
                         E("transport-belt", 2.5, -0.5, "east"),
                         E("burner-inserter", 2.5, -1.5, "south"),
                         E("stone-furnace", 3, -3)]}
    rep = v.validate(gd, plan, world)
    assert rep["stats"]["burners"]["fuel_on_belt"] == 2, rep


# ------------------------------------------------------------------ MCP tool

async def test_plan_rates_tool(tools, fake_game):
    r = await tools.call("plan_rates", {"plan": GEARS, "inputs": {"1": {"iron-plate": 3}}})
    assert r["status"] == "ok" and r["outputs"] == {"iron-gear-wheel": 0.43}
    t = await tools.call("plan_rates", {"plan": GEARS, "inputs": {"1": {"iron-plate": 3}},
                                        "tiled": {"copies": 3, "dx": 2, "dy": 0}})
    assert t["status"] == "ok" and t["outputs"] == {"iron-gear-wheel": 1.29}
    assert t["tiled"] == {"k": 3, "dx": 2, "dy": 0, "first_short_copy": None}
    areas = []

    def tiles(area):
        areas.append(area)
        return {"water": {}, "resources": {"iron-ore": [[-20, -20, 60, 60]]}, "obstacles": {},
                "cliffs": {}, "entities": {}}
    fake_game.tiles_fn = tiles
    drills = {"entities": [E("electric-mining-drill", 1.5, 1.5, "north"),
                           E("transport-belt", 1.5, -0.5, "east"),
                           E("transport-belt", 2.5, -0.5, "east")]}  # out past the plan's edge
    d = await tools.call("plan_rates", {"plan": drills})
    assert d["status"] == "ok" and d["outputs"] == {"iron-ore": 0.5} and len(areas) == 1
    c = await tools.call("plan_check", {"plan": FURNACE_ROW,
                                        "inputs": {"0.5,0.5": {"iron-ore": 7, "lane": "right"}}})
    assert c["status"] == "ok" and "burner_no_fuel" in c["counts"]


@pytest.mark.parametrize("args,match", [
    ({"plan": GEARS, "inputs": []}, "inputs must be"),
    ({"plan": GEARS, "inputs": {"1": {"iron-plate": -1}}}, "0 or more"),
    ({"plan": GEARS, "inputs": {"1": {"iron-plate": 1e9}}}, "at most"),
    ({"plan": GEARS, "inputs": {"1": {"Iron Plate": 1}}}, "item names"),
    ({"plan": GEARS, "inputs": {"9": {"iron-plate": 1}}}, "nothing of the plan"),
    ({"plan": GEARS, "tiled": {"copies": 2, "dx": 0, "dy": 0}}, "stack"),
    ({"plan": GEARS, "tiled": {"copies": 99, "dx": 2, "dy": 0}}, "copies"),
    ({"plan": {"entities": [E("assembling-machine-2", 0.5, 0.5, recipe=3)]}}, "recipe"),
])
async def test_plan_rates_bad_args(tools, args, match):
    r = await tools.call("plan_rates", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and match in r["detail"], r


async def test_build_plan_passes_a_recipe_to_the_mod(tools, fake_game):
    r = await tools.call("build_plan", {"entities": [E("assembling-machine-2", 0.5, 0.5,
                                                       recipe="iron-gear-wheel")],
                                        "why": "test"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1][1]["entities"][0]["recipe"] == "iron-gear-wheel"
    r = await tools.call("build_plan", {"entities": [E("assembling-machine-2", 0.5, 0.5,
                                                       recipe=3)], "why": "test"})
    assert r["status"] == "error" and "recipe" in r["detail"]


def test_geometry_carries_the_recipe(gd):
    moved = g.transform(gd, GEARS, 3, 0)
    assert moved["entities"][2]["recipe"] == "iron-gear-wheel"


# ------------------------------------------------------------------ lane load against capacity

def test_a_lane_offered_more_than_it_carries_is_over_capacity(gd):
    plan = {"entities": [E("transport-belt", x + 0.5, 0.5, "east") for x in range(6)]}
    r = flow.estimate(gd, plan, {"0.5,0.5": [{"iron-plate": 10, "lane": "left"},
                                             {"copper-plate": 4, "lane": "right"}]})
    left, right = lane(r, "entities[1]", "left"), lane(r, "entities[1]", "right")
    assert left["capacity_per_s"] == 7.5 and left["per_s"] == 7.5
    assert left["over_capacity"] == {"at": "entities[1]", "offered_per_s": 10.0,
                                     "offered": {"iron-plate": 10.0}}
    assert "over_capacity" not in right and right["capacity_per_s"] == 7.5
    assert r["belt_lanes_over_capacity"] == 1
    assert r["warnings_count"].get("lane_over_capacity") == 1


def test_a_side_load_onto_a_busy_lane_is_over_capacity_where_it_joins(gd):
    # 6/s on the south belt's right lane, and a side-load of 6/s from the west onto that lane
    plan = {"entities": [E("transport-belt", -0.5, 1.5, "east"),
                         *[E("transport-belt", 0.5, y + 0.5, "south") for y in range(4)]]}
    r = flow.estimate(gd, plan, {"-0.5,1.5": {"iron-plate": 6, "lane": "left"},
                                 "0.5,0.5": {"copper-plate": 6, "lane": "right"}})
    over = [b for b in r["belts"] if b.get("over_capacity")]
    assert len(over) == 1 and over[0]["lane"] == "right"
    assert over[0]["over_capacity"]["offered_per_s"] == 12.0
    assert over[0]["over_capacity"]["at"] == "entities[3]"   # the belt the side-load joins


def test_a_lane_within_its_capacity_is_not_flagged(gd):
    plan = {"entities": [E("transport-belt", x + 0.5, 0.5, "east") for x in range(6)]}
    r = flow.estimate(gd, plan, {"0.5,0.5": {"iron-plate": 15}})
    assert r["belt_lanes_over_capacity"] == 0
    assert all("over_capacity" not in b for b in r["belts"])


# ------------------------------------------------------------------ junction risks

def junction_plan(side_item_input, consumer_recipe="iron-gear-wheel", side_lane_items=None):
    """An iron line east along y 0 (x 0..7) feeding an assembler at the end through an
    inserter; a belt from the south side-loads at x 3 (onto the right lane)."""
    ents = [*[E("transport-belt", x + 0.5, 0.5, "east") for x in range(8)],
            E("transport-belt", 3.5, 2.5, "north"), E("transport-belt", 3.5, 1.5, "north"),
            E("inserter", 7.5, 1.5, "north"),
            E("assembling-machine-2", 7.5, 3.5, recipe=consumer_recipe)]
    inputs = {"0.5,0.5": {"iron-plate": 3, "lane": side_lane_items or "both"},
              "3.5,2.5": side_item_input}
    return {"entities": ents}, inputs


def risks(gd, plan, inputs):
    return [r for r in flow.junction_risks(gd, plan, inputs) if r["kind"] == "side_load"]


def test_coal_side_loaded_onto_an_iron_line_is_a_junction_risk(gd):
    plan, inputs = junction_plan({"coal": 2})
    (r,) = risks(gd, plan, inputs)
    assert r["at"] == "entities[4]" and r["joins_lane"] == "right" and r["items"] == ["coal"]
    assert r["unwanted"] == ["coal"] and r["mixes_with"] == ["iron-plate"]
    assert r["why"].startswith("a side-load from the south fills the right lane whenever it "
                               "has a gap")
    assert "take only iron-plate" in r["why"]
    # plan_check says it as a warning
    rep = v.validate(gd, plan, inputs=inputs)
    (w,) = [x for x in rep["warnings"] if x["code"] == "junction_risk"]
    assert w["ref"] == "entities[4]" and w["unwanted"] == ["coal"] and w["joins_lane"] == "right"


def test_a_side_load_of_the_same_item_is_no_risk(gd):
    plan, inputs = junction_plan({"iron-plate": 2})
    assert risks(gd, plan, inputs) == []


def test_a_side_load_onto_an_empty_lane_the_consumers_take_is_no_risk(gd):
    # iron on the left lane only: cable onto the empty right lane, and the circuits take both
    plan, inputs = junction_plan({"copper-cable": 2}, consumer_recipe="electronic-circuit",
                                 side_lane_items="left")
    assert risks(gd, plan, inputs) == []


def test_a_side_load_mixing_into_a_lane_of_another_wanted_item_is_told(gd):
    plan, inputs = junction_plan({"copper-cable": 2}, consumer_recipe="electronic-circuit")
    (r,) = risks(gd, plan, inputs)
    assert "unwanted" not in r and r["mixes_with"] == ["iron-plate"]
