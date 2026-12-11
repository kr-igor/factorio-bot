"""planning/rail.py: rail routes between two points the caller chose. The geometry table is the
game's own (measured on 2.1.25: ends of every piece in every shape, see the module); here the
planner's output is checked piece by piece against that table (every piece's end meets the next
piece's end), on hand-written worlds; the rail_line tool over FakeGame. Worlds here are
test-author fixtures; Claude never sees them."""
import json
from pathlib import Path

import pytest

from autopilot.planning import rail as R
from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def world(**kw):
    w = {"water": {}, "resources": {}, "obstacles": {}, "cliffs": [], "entities": [],
         "uncharted": []}
    w.update(kw)
    return w


def ends_of(e):
    """The two ends of a plan entity, absolute: [(x, y, direction 0-15)]."""
    for name, d, a, b in R._PIECES:
        if name == e["name"] and R.NAMES[d] == e["direction"]:
            return [(e["x"] + o[0], e["y"] + o[1], o[2]) for o in (a, b)]
    raise AssertionError(f"no such piece {e}")


def walk(res):
    """Follow the plan from its start: every piece must have an end at the frontier point
    pointing back at it; returns the last frontier (x, y, direction)."""
    s = res["start"]
    front = (s["x"], s["y"], R.NAMES.index(s["direction"]))
    for e in res["plan"]["entities"]:
        a, b = ends_of(e)
        if (a[0], a[1]) == front[:2] and a[2] == (front[2] + 8) % 16:
            front = b
        elif (b[0], b[1]) == front[:2] and b[2] == (front[2] + 8) % 16:
            front = a
        else:
            raise AssertionError(f"{e} does not meet the frontier {front}")
    return front


def test_the_table_is_closed_every_piece_ends_on_the_grid_its_phase_says():
    for name, d, a, b in R._PIECES:
        px, py = R._phase(name, d)
        # every end of every piece is an end phase of its heading
        for o in (a, b):
            assert ((px + o[0]) % 2, (py + o[1]) % 2) in R.END_PHASES[o[2]]


def test_a_straight_line_is_straight_rails_two_tiles_apart(gd):
    res = R.rail_line(gd, {"x": 1, "y": 0, "direction": "east"},
                      {"x": 101, "y": 0, "direction": "east"})
    ents = res["plan"]["entities"]
    assert res["curves"] == 0 and res["items"] == {"rail": len(ents)} and len(ents) == 50
    assert {e["name"] for e in ents} == {"straight-rail"}
    assert {e["direction"] for e in ents} == {"east"}
    assert [e["x"] for e in ents] == sorted(e["x"] for e in ents)
    assert all(b["x"] - a["x"] == 2 and a["y"] == b["y"] for a, b in zip(ents, ents[1:]))
    assert walk(res)[:2] == (res["end"]["x"], res["end"]["y"])
    assert res["start"]["direction"] == "east" and res["end"]["direction"] == "east"


def test_start_and_goal_snap_to_rail_ends_and_say_so(gd):
    res = R.rail_line(gd, {"x": 0.3, "y": 7.9, "direction": "east"},
                      {"x": 40.2, "y": 8.4, "direction": "east"})
    assert (res["start"]["x"] % 2, res["start"]["y"] % 2) == (0, 1)  # east ends: even x, odd y
    assert (res["start"]["y"], res["end"]["y"]) == (7, 9)  # the odd rows nearest 7.9 and 8.4


@pytest.mark.parametrize("goal,direction", [
    ({"x": 61, "y": 61}, "south"), ({"x": 120, "y": 60}, "east"), ({"x": 60, "y": 60}, "southeast"),
    ({"x": 80, "y": -33}, "east"), ({"x": 60, "y": 30}, "northeast"),
    ({"x": -40, "y": 10}, "west")])
def test_every_route_is_a_chain_of_connecting_pieces(gd, goal, direction):
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {**goal, "direction": direction})
    assert "error" not in res, res
    assert walk(res) == (res["end"]["x"], res["end"]["y"], R.NAMES.index(direction))
    assert res["pieces"] == len(res["plan"]["entities"])
    for e in res["plan"]["entities"]:
        px, py = R._phase(e["name"], R.NAMES.index(e["direction"]))
        assert (e["x"] % 2, e["y"] % 2) == (px, py)  # on the piece's own grid


def test_a_sideways_shift_uses_curves_and_comes_back_to_its_heading(gd):
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 100, "y": 21,
                                                                    "direction": "east"})
    assert res["curves"] >= 4
    assert res["end"]["direction"] == "east"
    kinds = {e["name"] for e in res["plan"]["entities"]}
    assert "curved-rail-a" in kinds and "curved-rail-b" in kinds


def test_water_is_gone_round(gd):
    w = world(water={"deep": [[40, -10, 4, 22]]})
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 100, "y": 1,
                                                                   "direction": "east"}, world=w)
    assert "error" not in res and res["curves"] >= 4
    tiles = set()
    for e in res["plan"]["entities"]:
        i = next(p for p in R.PIECES if p.name == e["name"] and R.NAMES[p.d] == e["direction"])
        tiles |= {(e["x"] + ox, e["y"] + oy) for ox, oy in i.tiles}
    assert not any(40 <= x < 44 and -10 <= y < 12 for x, y in tiles)


def test_no_route_through_a_wall_of_water_in_the_box(gd):
    w = world(water={"deep": [[40, -200, 4, 400]]})
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 100, "y": 1,
                                                                   "direction": "east"}, world=w)
    assert res["error"] == "no_route"
    assert res["blocked"] and res["blocked_by"].get("water")


def test_trees_are_crossed_when_cheaper_and_listed(gd):
    # a tree row across the whole search box: the only way is through it
    trees = {"tree-01": [[50, y] for y in range(-60, 60)]}
    w = world(obstacles=trees)
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 100, "y": 1,
                                                                   "direction": "east"}, world=w)
    assert "error" not in res
    assert res["obstacles"]["count"] >= 1 and res["obstacles"]["names"] == ["tree-01"]


def test_uncharted_ground_is_never_free(gd):
    # chunk column 1 (x 32..63) is uncharted over the whole search box
    w = world(uncharted=[[1, k] for k in range(-3, 4)])
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 100, "y": 1,
                                                                   "direction": "east"}, world=w)
    assert res["error"] == "no_route" and res["blocked_by"].get("uncharted")


def test_existing_rails_do_not_block_the_start(gd):
    w = world(entities=[{"name": "straight-rail", "x": -1, "y": 1, "direction": "east"}])
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 20, "y": 1,
                                                                   "direction": "east"}, world=w)
    assert "error" not in res


def test_bad_arguments(gd):
    with pytest.raises(R.RailError, match="direction"):
        R.rail_line(gd, {"x": 0, "y": 0}, {"x": 20, "y": 0, "direction": "east"})
    with pytest.raises(R.RailError, match="one of"):
        R.rail_line(gd, {"x": 0, "y": 0, "direction": "up"}, {"x": 20, "y": 0})
    with pytest.raises(R.RailError, match="numbers"):
        R.rail_line(gd, {"x": "a", "y": 0, "direction": "east"}, {"x": 20, "y": 0})
    with pytest.raises(R.RailError, match="in parts"):
        R.rail_line(gd, {"x": 0, "y": 0, "direction": "east"}, {"x": 1000, "y": 0})


def test_a_long_line_is_one_plan_up_to_the_search_box(gd):
    # a search box is at most MAX_SIDE wide: a line that long is laid in parts
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 290, "y": 1,
                                                                   "direction": "east"}, margin=2)
    assert res["pieces"] == 145 and "note" not in res


def test_the_plan_goes_straight_into_build_plan_entries(gd):
    res = R.rail_line(gd, {"x": 0, "y": 1, "direction": "east"}, {"x": 40, "y": 11,
                                                                   "direction": "south"})
    json.dumps(res)
    for e in res["plan"]["entities"]:
        assert set(e) == {"name", "x", "y", "direction"}
