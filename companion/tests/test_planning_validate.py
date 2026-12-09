"""planning/validate.py: one small hand-written fixture per finding code, a valid module (tiled
twice: ok; moved by one tile: seam errors), the world (water, ore, cliffs, trees, uncharted
chunks, buildings already there), determinism and result size; plan_check over FakeGame. Plans
here are test-author fixtures; Claude never sees them."""
import json
from pathlib import Path

import pytest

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


def codes(rep, level=None):
    if level is None:
        return set(rep["counts"])
    return {f["code"] for f in rep[level]}


def _size(x) -> int:
    return len(json.dumps(x, separators=(",", ":")))


def world(**kw):
    w = {"water": {}, "resources": {}, "obstacles": {}, "cliffs": [], "entities": [],
         "uncharted": []}
    w.update(kw)
    return w


# A test-author module: an iron trunk south at x 0, an inserter into an assembler, an inserter
# out onto a product belt south at x 6, two poles (the network's source is outside the module).
MODULE = {"entities": [
    *[E("transport-belt", 0.5, y + 0.5, "south") for y in range(5)],
    E("inserter", 1.5, 2.5, "west"),
    E("assembling-machine-2", 3.5, 2.5),
    E("inserter", 5.5, 2.5, "west"),
    *[E("transport-belt", 6.5, y + 0.5, "south") for y in range(5)],
    E("small-electric-pole", 1.5, 1.5),
    E("small-electric-pole", 5.5, 1.5),
]}


# ------------------------------------------------------------------ the good module

def test_valid_module_is_ok_with_only_the_power_source_warning(gd):
    rep = v.validate(gd, MODULE)
    assert rep["ok"] is True, rep["errors"]
    assert codes(rep) == {"power_no_source"}
    st = rep["stats"]
    assert st["entities"] == 15 and st["bbox"] == {"x1": 0, "y1": 0, "x2": 7, "y2": 5}
    assert st["power"] == {"electric": 3, "covered": 3, "poles": 2, "networks": 1}
    assert st["belts"]["edge_inputs_count"] == 2 and st["belts"]["edge_outputs_count"] == 2
    assert st["world"].startswith("not checked")


def test_valid_module_tiled_twice_is_ok_and_one_tile_off_is_not(gd):
    rep = v.validate_tiling(gd, MODULE, 0, 5)
    assert rep["ok"] is True, rep["errors"]
    assert rep["tiled"]["belts_joined"] == 2 and rep["tiled"]["gaps"] == 0
    assert rep["tiled"]["poles_in_reach"] >= 1
    assert rep["stats"]["entities"] == 30
    off = v.validate_tiling(gd, MODULE, 1, 5)
    assert off["ok"] is False
    assert "seam_belt_gap" in codes(off, "errors")
    gap = next(f for f in off["errors"] if f["code"] == "seam_belt_gap")
    assert gap["ref"].startswith("copy 1: entities[")
    apart = v.validate_tiling(gd, MODULE, 0, 12)
    assert "seam_poles_apart" in codes(apart, "errors") and "seam_belt_gap" in codes(apart)
    overlap = v.validate_tiling(gd, MODULE, 0, 4)
    assert "overlap" in codes(overlap, "errors")
    o = next(f for f in overlap["errors"] if f["code"] == "overlap")
    assert o["ref"].startswith("copy 2: ") and o["other"].startswith("copy 1: ")


def test_side_and_head_on_seams(gd):
    head = v.validate_tiling(gd, {"entities": [E("transport-belt", 2.5, 0.5, "east"),
                                               E("transport-belt", 0.5, 0.5, "west")]}, 3, 0)
    assert "seam_belt_blocked" in codes(head, "errors")


# ------------------------------------------------------------------ one fixture per code

BAD = [
    ("overlap", {"entities": [E("stone-furnace", 1, 1), E("stone-furnace", 2, 2)]}),
    ("unknown_entity", {"entities": [E("no-such-thing", 0.5, 0.5)]}),
    ("bad_line", {"lines": [{"item": "iron-plate", "from": {"x": 0, "y": 0},
                             "to": {"x": 3, "y": 0}}]}),
    ("inserter_nothing_to_pick", {"entities": [E("burner-inserter", 0.5, 0.5),
                                               E("wooden-chest", 0.5, 1.5)]}),
    ("inserter_drops_on_ground", {"entities": [E("wooden-chest", 0.5, -0.5),
                                               E("burner-inserter", 0.5, 0.5)]}),
    ("inserter_wrong_target", {"entities": [E("small-electric-pole", 0.5, -0.5),
                                            E("burner-inserter", 0.5, 0.5),
                                            E("wooden-chest", 0.5, 1.5)]}),
    ("no_power", {"entities": [E("wooden-chest", 0.5, -0.5), E("inserter", 0.5, 0.5),
                               E("wooden-chest", 0.5, 1.5)]}),
    ("belt_head_on", {"entities": [E("transport-belt", 0.5, 0.5, "east"),
                                   E("transport-belt", 1.5, 0.5, "west")]}),
    ("belt_blocked", {"entities": [E("transport-belt", 1.5, -0.5, "south"),  # a splitter's side
                                   E("splitter", 1.5, 1, "east")]}),
    ("belt_underground_unpaired", {"entities": [E("underground-belt", 0.5, 0.5, "east"),
                                                E("underground-belt", 7.5, 0.5, "east")]}),
    ("pipe_surface_run", {"entities": [E("pipe", x + 0.5, 0.5) for x in range(3)]}),
    ("pipe_underground_unpaired", {"entities": [E("pipe-to-ground", 0.5, 0.5, "west")]}),
    ("burner_not_fed", {"entities": [E("stone-furnace", 1, 1)]}),
    ("fluid_mix", {"entities": [E("offshore-pump", 0.5, 0.5),  # water into a steam engine
                                E("steam-engine", 0.5, 3.5)]}),
]


@pytest.mark.parametrize("code,plan", BAD, ids=[c for c, _ in BAD])
def test_each_error_code(gd, code, plan):
    rep = v.validate(gd, plan)
    assert rep["ok"] is False
    assert code in codes(rep, "errors"), rep
    f = next(f for f in rep["errors"] if f["code"] == code)
    assert f["msg"].endswith(".") and "ref" in f


WARN = [
    ("belt_side_load", {"entities": [E("transport-belt", 0.5, 0.5, "south"),
                                     E("transport-belt", 1.5, 0.5, "south"),
                                     E("transport-belt", 0.5, 1.5, "east"),
                                     E("transport-belt", 1.5, 1.5, "south")]}),
    ("belt_dead_end", {"entities": [E("transport-belt", 0.5, 0.5, "east"),
                                    E("wooden-chest", 1.5, 0.5)]}),
    ("belt_loop", {"entities": [E("transport-belt", 0.5, 0.5, "east"),
                                E("transport-belt", 1.5, 0.5, "south"),
                                E("transport-belt", 1.5, 1.5, "west"),
                                E("transport-belt", 0.5, 1.5, "north")]}),
    ("inserter_belt_to_belt", {"entities": [E("transport-belt", 0.5, -0.5, "east"),
                                            E("burner-inserter", 0.5, 0.5),
                                            E("transport-belt", 0.5, 1.5, "east")]}),
    ("power_no_source", {"entities": [E("small-electric-pole", 0.5, 0.5)]}),
    ("fluid_unconnected", {"entities": [E("offshore-pump", 0.5, 0.5)]}),
    ("fluid_no_source", {"entities": [E("steam-engine", 0.5, 0.5, "east"),
                                      E("small-electric-pole", 0.5, 2.5)]}),
    ("pipe_surface_run_forced", {"entities": [  # a U: every other pipe connects sideways
        E("pipe", 0.5, 0.5), E("pipe", 1.5, 0.5), E("pipe", 2.5, 0.5),
        E("pipe", 0.5, 1.5), E("pipe", 2.5, 1.5)]}),
    ("fuel_source_unknown", {"entities": [E("transport-belt", 0.5, -0.5, "east"),
                                          E("burner-inserter", 0.5, 0.5),
                                          E("stone-furnace", 1, 2.5)]}),
    ("drill_drops_on_ground", {"entities": [E("burner-mining-drill", 1, 1)]}),
]


@pytest.mark.parametrize("code,plan", WARN, ids=[c for c, _ in WARN])
def test_each_warning_code(gd, code, plan):
    rep = v.validate(gd, plan)
    assert code in codes(rep, "warnings"), rep


def test_a_belt_turns_where_one_belt_feeds_its_side_and_none_its_back(gd):
    rep = v.validate(gd, {"entities": [E("transport-belt", 0.5, 0.5, "east"),
                                       E("transport-belt", 1.5, 0.5, "south"),
                                       E("transport-belt", 1.5, 1.5, "south")]})
    assert rep["ok"] and "belt_side_load" not in codes(rep)


def test_underground_belts_pair_within_reach(gd):
    ok = v.validate(gd, {"entities": [E("underground-belt", 0.5, 0.5, "east"),
                                      E("underground-belt", 5.5, 0.5, "east")]})
    assert "belt_underground_unpaired" not in codes(ok)
    far = v.validate(gd, {"entities": [E("underground-belt", 0.5, 0.5, "east"),
                                       E("underground-belt", 6.5, 0.5, "east")]})
    assert far["counts"]["belt_underground_unpaired"] == 2


def test_pipe_to_ground_pairs_at_ten_not_eleven(gd):
    def pair(dist):
        return v.validate(gd, {"entities": [E("pipe-to-ground", 0.5, 0.5, "west"),
                                            E("pipe-to-ground", dist + 0.5, 0.5, "east")]})
    assert "pipe_underground_unpaired" not in codes(pair(10))
    assert pair(11)["counts"]["pipe_underground_unpaired"] == 2
    # a pipe-to-ground lying along the axis between them takes the connection
    blocked = v.validate(gd, {"entities": [E("pipe-to-ground", 0.5, 0.5, "west"),
                                           E("pipe-to-ground", 3.5, 0.5, "west"),
                                           E("pipe-to-ground", 6.5, 0.5, "east")]})
    assert "pipe_underground_unpaired" in codes(blocked)


def test_pipe_lines_are_laid_underground_as_build_plan_lays_them(gd):
    rep = v.validate(gd, {"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5},
                                     "to": {"x": 24.5, "y": 0.5}}]})
    assert "pipe_surface_run" not in codes(rep)
    assert rep["stats"]["pipes"] == {"plain": 0, "underground": 6}  # 3 pairs
    rest = v.validate(gd, {"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5},
                                      "to": {"x": 11.5, "y": 0.5}}]})
    assert rest["stats"]["pipes"] == {"plain": 1, "underground": 2}  # a pair + the remainder
    assert rest["ok"] and "pipe_surface_run" not in codes(rest)
    flat = v.validate(gd, {"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5},
                                      "to": {"x": 4.5, "y": 0.5}, "underground": False}]})
    f = next(f for f in flat["errors"] if f["code"] == "pipe_surface_run")
    assert f["ref"] == "lines[1] tile 1"


def test_offshore_pump_box_rule(gd):
    # measured 2.1.25: a belt beside the pump places (boxes touch), a second pump doesn't
    beside = v.validate(gd, {"entities": [E("offshore-pump", 0.5, 0.5),
                                          E("wooden-chest", 1.5, 0.5),
                                          E("wooden-chest", -0.5, 0.5)]})
    assert "overlap" not in codes(beside)
    two = v.validate(gd, {"entities": [E("offshore-pump", 0.5, 0.5), E("offshore-pump", 1.5, 0.5)]})
    assert "overlap" in codes(two, "errors")
    assert g.collide(gd, E("offshore-pump", 0.5, 0.5), E("offshore-pump", 1.5, 0.5))
    assert not g.collide(gd, E("offshore-pump", 0.5, 0.5), E("transport-belt", 1.5, 0.5))


def test_power_chain_from_a_steam_engine(gd):
    plan = {"entities": [
        E("steam-engine", 4.5, 6.5, "east"), E("small-electric-pole", 2.5, 9.5),
        E("small-electric-pole", 9.5, 9.5), E("wooden-chest", 9.5, 10.5),
        E("inserter", 9.5, 11.5), E("wooden-chest", 9.5, 12.5)]}
    rep = v.validate(gd, plan)
    assert "power_no_source" not in codes(rep) and "no_power" not in codes(rep)
    far = dict(plan, entities=plan["entities"][:2] + [E("small-electric-pole", 12.5, 9.5)]
               + plan["entities"][3:])
    rep = v.validate(gd, far)
    assert "power_no_source" in codes(rep) and "no_power" in codes(rep)


# ------------------------------------------------------------------ the world

def test_water_cliffs_trees_and_unknown_ground(gd):
    w = world(water={"water": [[0, 0, 2, 2]]}, obstacles={"tree-01": [[5, 0]]},
              cliffs=[{"x": 10, "y": 1, "orientation": "west-to-east"}], uncharted=[[1, 0]])
    rep = v.validate(gd, {"entities": [E("wooden-chest", 1.5, 1.5), E("wooden-chest", 5.5, 0.5),
                                       E("wooden-chest", 10.5, 0.5),
                                       E("wooden-chest", 40.5, 0.5)]}, w)
    by = {f["code"]: f["ref"] for f in rep["errors"] + rep["warnings"]}
    assert by["on_water"] == "entities[1]" and by["obstacle"] == "entities[2]"
    assert by["cliff"] == "entities[3]" and by["unknown_ground"] == "entities[4]"
    assert rep["stats"]["world"]["uncharted_chunks"] == 1
    assert rep["stats"]["world"]["unknown_ground_tiles"] == 1


def test_offshore_pump_needs_the_shore(gd):
    w = world(water={"water": [[-1, -3, 3, 2]]})  # rows y -3, -2 are water
    ok = v.validate(gd, {"entities": [E("offshore-pump", 0.5, -0.5)]}, w)
    assert "pump_not_on_shore" not in codes(ok)
    bad = v.validate(gd, {"entities": [E("offshore-pump", 0.5, 0.5)]}, w)
    assert "pump_not_on_shore" in codes(bad, "errors")
    wet = v.validate(gd, {"entities": [E("offshore-pump", 0.5, -2.5)]}, w)
    assert "pump_not_on_shore" in codes(wet, "errors")


def test_drills_and_ore(gd):
    w = world(resources={"iron-ore": [[0, 0, 5, 5, 5000]], "copper-ore": [[5, 0, 2, 5, 100]]})
    plan = {"entities": [E("electric-mining-drill", 2.5, 2.5, "north"),
                         E("wooden-chest", 2.5, 0.5)]}
    rep = v.validate(gd, plan, w)
    assert not codes(rep) & {"drill_no_ore", "drill_little_ore", "drill_mixed_ore"}
    mixed = v.validate(gd, {"entities": [E("electric-mining-drill", 4.5, 2.5),
                                         E("wooden-chest", 4.5, 0.5)]}, w)
    assert "drill_mixed_ore" in codes(mixed)
    little = v.validate(gd, {"entities": [E("electric-mining-drill", 7.5, 2.5),
                                          E("wooden-chest", 7.5, 0.5)]}, w)
    assert "drill_little_ore" in codes(little)
    none = v.validate(gd, {"entities": [E("electric-mining-drill", 20.5, 2.5),
                                        E("wooden-chest", 20.5, 0.5)]}, w)
    assert "drill_no_ore" in codes(none, "errors")


def test_world_buildings(gd):
    w = world(entities=[{"name": "wooden-chest", "type": "container", "x": 0.5, "y": 0.5},
                        {"name": "stone-furnace", "type": "furnace", "x": 4, "y": 4,
                         "force": "enemy"},
                        {"name": "small-electric-pole", "type": "electric-pole", "x": 9.5,
                         "y": 0.5},
                        {"name": "steam-engine", "type": "generator", "x": 14.5, "y": 0.5,
                         "direction": "east"}])
    rep = v.validate(gd, {"entities": [
        E("wooden-chest", 0.5, 0.5),  # already built: not a collision
        E("wooden-chest", 4.5, 4.5),  # on the enemy furnace
        E("small-electric-pole", 3.5, 0.5),  # wires to the world's pole
        E("inserter", 3.5, 1.5, "north")]}, w)  # picks from (3.5, 0.5)? the pole: wrong
    assert rep["stats"]["world"]["already_built"] == 1
    hit = next(f for f in rep["errors"] if f["code"] == "collides_with_world")
    assert hit["ref"] == "entities[2]" and "enemy" in hit["msg"]
    assert "power_no_source" not in codes(rep) and "no_power" not in codes(rep)
    assert "inserter_wrong_target" in codes(rep)


def test_belt_into_the_world_and_pipe_line_end_beside_world_fluid(gd):
    w = world(entities=[{"name": "transport-belt", "type": "transport-belt", "x": 3.5,
                         "y": 0.5, "direction": "east"}])
    rep = v.validate(gd, {"entities": [E("transport-belt", x + 0.5, 0.5, "east")
                                       for x in range(3)]}, w)
    assert "belt_dead_end" not in codes(rep)
    head = v.validate(gd, {"entities": [E("transport-belt", 2.5, 0.5, "east"),
                                        E("transport-belt", 4.5, 0.5, "west")]},
                      world(entities=[{"name": "transport-belt", "type": "transport-belt",
                                       "x": 3.5, "y": 0.5, "direction": "north"}]))
    assert head["counts"] == {"belt_side_load": 2}  # both side-load onto the world's belt


# ------------------------------------------------------------------ results

def test_same_input_same_output_and_small_results(gd):
    a = v.validate_tiling(gd, MODULE, 0, 5)
    assert a == v.validate_tiling(gd, MODULE, 0, 5)
    junk = {"entities": [E("stone-furnace", 1 + (i % 7) * 0.5, 1 + (i // 7) * 0.5)
                         for i in range(200)]}
    rep = v.validate(gd, junk)
    assert rep["errors_count"] > v.ERRORS_CAP and len(rep["errors"]) <= v.ERRORS_CAP
    assert sum(rep["counts"].values()) == rep["errors_count"] + rep["warnings_count"]
    assert _size(rep) < 8000
    big = g.tile(gd, MODULE, 20, 0, 5)
    assert _size(v.validate(gd, big)) < 8000


# ------------------------------------------------------------------ MCP tool

async def test_plan_check_reads_the_world_around_the_plan(tools, fake_game):
    areas = []

    def tiles(area):
        areas.append(area)
        return {"water": {"water": [[2, 2, 1, 1]]}, "resources": {}, "obstacles": {},
                "cliffs": {}, "entities": {}, "uncharted": [[5, 5]]}
    fake_game.tiles_fn = tiles
    r = await tools.call("plan_check", {"plan": MODULE})
    assert r["status"] == "ok" and r["ok"] is False
    assert "on_water" in r["counts"]  # the assembler stands on (2, 2)
    assert areas[0] == {"x1": -10, "y1": -10, "x2": 17, "y2": 15}
    assert r["stats"]["world"]["uncharted_chunks"] == 1
    fake_game.tiles_fn = lambda area: {"water": {}, "resources": {}, "obstacles": {},
                                       "cliffs": {}, "entities": {}}
    t = await tools.call("plan_check", {"plan": MODULE, "tiled": {"dx": 0, "dy": 5}})
    assert t["status"] == "ok" and t["ok"] is True and t["tiled"]["belts_joined"] == 2
    off = await tools.call("plan_check", {"plan": MODULE, "tiled": {"dx": 1, "dy": 5}})
    assert off["ok"] is False and "seam_belt_gap" in off["counts"]


@pytest.mark.parametrize("args,match", [
    ({"plan": MODULE, "tiled": {"dx": 0, "dy": 0}}, "stack"),
    ({"plan": MODULE, "tiled": {"dx": 1.5, "dy": 0}}, "dx"),
    ({"plan": MODULE, "tiled": [1, 2]}, "tiled"),
    ({"plan": {"entities": [E("wooden-chest", 0.5, 0.5), E("wooden-chest", 900.5, 0.5)]}},
     "in parts"),
    ({"plan": {"entities": []}}, "no entities"),
])
async def test_plan_check_bad_args(tools, args, match):
    r = await tools.call("plan_check", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and match in r["detail"]


def test_fit_keeps_results_small():
    from autopilot.tools import RESULT_BYTES, _fit
    f = {"code": "x", "msg": "y" * 600}
    r = _fit({"ok": False, "errors": [f] * 15, "warnings": [f] * 10, "counts": {"x": 25},
              "stats": {}})
    assert _size(r) <= RESULT_BYTES and r["warnings"] == [] and r["errors_listed"] < 15


def test_a_pipe_line_already_built_as_planned_is_already_built(gd):
    plan = {"lines": [{"item": "pipe", "from": {"x": 0.5, "y": 0.5}, "to": {"x": 0.5, "y": 4.5}}]}
    w = world(entities=[
        {"name": "pipe-to-ground", "type": "pipe-to-ground", "x": 0.5, "y": 0.5},
        {"name": "pipe-to-ground", "type": "pipe-to-ground", "x": 0.5, "y": 4.5,
         "direction": "south"}])
    rep = v.validate(gd, plan, w)
    assert rep["stats"]["world"]["already_built"] == 2 and "collides_with_world" not in \
        rep["counts"], rep
