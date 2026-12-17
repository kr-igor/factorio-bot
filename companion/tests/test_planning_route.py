"""planning/route.py: belt and pipe routes between two points the caller chose, on hand-written
worlds (water, buildings, belts, uncharted chunks, a plan to avoid), checked with the validator;
the route tool over FakeGame. Worlds here are test-author fixtures; Claude never sees them."""
import json
from pathlib import Path

import pytest

from autopilot.planning import flow
from autopilot.planning import geometry as g
from autopilot.planning import route as R
from autopilot.planning import validate as v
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


def P(x, y, d=None):
    p = {"x": x + 0.5, "y": y + 0.5}
    if d:
        p["direction"] = d
    return p


def parts(gd, r):
    """The route's entities with lines expanded as build_plan lays them (no world)."""
    return g._parts(gd, r["plan"])


def tiles_of(gd, r):
    return {g.tile_of(p["x"], p["y"]) for p in parts(gd, r)}


def names(gd, r):
    out = {}
    for p in parts(gd, r):
        out[p["name"]] = out.get(p["name"], 0) + 1
    return out


def wall(x1, y1, x2, y2, name="stone-wall"):
    return [{"name": name, "x": x + 0.5, "y": y + 0.5} for y in range(y1, y2)
            for x in range(x1, x2)]


# ------------------------------------------------------------------ pipes

def test_straight_pipe_of_25_tiles_is_three_pairs(gd):
    r = R.route(gd, "pipe", P(0, 0, "east"), P(24, 0, "east"), world=world())
    assert r["check"]["ok"] is True, r["check"]
    assert names(gd, r) == {"pipe-to-ground": 6}  # 3 pairs, no plain pipe needed
    assert r["pairs"] == 3 and r["length"] == 25 and r["items"] == {"pipe-to-ground": 6}
    ents = r["plan"]["entities"]
    # the entrance's open side faces back (the source), the last exit's ahead (the consumer)
    assert ents[0] == {"name": "pipe-to-ground", "x": 0.5, "y": 0.5, "direction": "west"}
    assert ents[-1] == {"name": "pipe-to-ground", "x": 24.5, "y": 0.5, "direction": "east"}
    spans = [ents[i + 1]["x"] - ents[i]["x"] for i in range(0, 6, 2)]
    assert all(1 <= s <= 10 for s in spans)  # measured: at most 9 tiles between


def test_pipe_goes_round_a_wall_too_thick_to_pass_under(gd):
    # a lake 12 tiles wide (x 5..16) from y -5 to 5: a pair spans at most 10
    lake = [[5, -5, 12, 11]]
    w = world(water={"water": lake})
    r = R.route(gd, "pipe", P(0, 0, "east"), P(22, 0, "east"), world=w)
    assert r["check"]["ok"] is True, r["check"]
    wet = {(x, y) for x in range(5, 17) for y in range(-5, 6)}
    assert not (tiles_of(gd, r) & wet)
    assert r["turns"] >= 2
    # corners (and ends that turn) are plain pipes; everything else goes underground
    plain = names(gd, r).get("pipe", 0)
    assert plain <= r["turns"] + 2
    assert names(gd, r)["pipe-to-ground"] >= 6


def test_pipe_passes_under_a_thin_wall_and_water(gd):
    w = world(water={"water": [[4, -20, 3, 41]]}, entities=wall(9, -20, 10, 21))
    r = R.route(gd, "pipe", P(0, 0, "east"), P(14, 0, "east"), world=w)
    assert r["check"]["ok"] is True and r["turns"] == 0
    assert names(gd, r) == {"pipe-to-ground": 4}


def test_plain_pipe_keeps_off_another_fluids_connection(gd):
    # a foreign pipe at (5, 1) connects to (5, 0): a plain pipe there would join it; the route
    # must turn at x 5 (goal north of it), so the corner moves off that tile
    w = world(entities=[{"name": "pipe", "x": 5.5, "y": 1.5}])
    r = R.route(gd, "pipe", P(0, 0, "east"), P(5, -6, "north"), world=w)
    assert r["check"]["ok"] is True, r["check"]
    assert (5, 0) not in tiles_of(gd, r)
    assert "fluids_mixed" not in r["check"]["counts"]


def test_pipe_pair_does_not_run_under_a_pipe_to_ground_on_its_line(gd):
    # a pipe-to-ground lying east-west at (6, 0) would take the pair's connection (place_line's
    # measured rule): no pair spans it
    w = world(entities=[{"name": "pipe-to-ground", "x": 6.5, "y": 0.5, "direction": "east"}])
    r = R.route(gd, "pipe", P(0, 0, "east"), P(12, 0, "east"), world=w)
    assert (6, 0) not in tiles_of(gd, r)
    for a, b in zip(r["plan"]["entities"], r["plan"]["entities"][1:]):
        if a["y"] == b["y"] == 0.5 and a["name"] == b["name"] == "pipe-to-ground":
            assert not (a["x"] < 6.5 < b["x"])


# ------------------------------------------------------------------ belts

def test_belt_crossing_another_belt_goes_underground(gd):
    trunk = [{"name": "transport-belt", "x": 5.5, "y": y + 0.5, "direction": "south"}
             for y in range(-40, 41)]
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=world(entities=trunk))
    assert r["check"]["ok"] is True, r["check"]
    assert r["pairs"] == 1 and r["turns"] == 0
    ug = [e for e in r["plan"]["entities"] if e["name"] == "underground-belt"]
    assert [e["type"] for e in ug] == ["input", "output"]
    assert all(e["direction"] == "east" for e in ug)  # the way items travel, both ends
    assert ug[0]["x"] < 5.5 < ug[1]["x"] and ug[1]["x"] - ug[0]["x"] <= 5
    # a pair costs the same whatever its span, so it spans as far as it may (fewer belts)
    assert r["items"] == {"transport-belt": 5, "underground-belt": 2}


def test_belt_gap_of_six_under_a_building_goes_round(gd):
    # a block 6 tiles wide (x 3..8): entrance at 2 and exit at 9 are 7 apart, more than 5
    w = world(entities=wall(3, -3, 9, 4))
    r = R.route(gd, "belt", P(0, 0, "east"), P(12, 0, "east"), world=w)
    assert r["check"]["ok"] is True, r["check"]
    block = {(x, y) for x in range(3, 9) for y in range(-3, 4)}
    assert not (tiles_of(gd, r) & block)
    assert r["pairs"] == 0 and r["turns"] == 4


def test_belt_under_a_thin_block_when_going_round_is_longer(gd):
    w = world(entities=wall(4, -3, 8, 4))  # 4 wide: entrance at 3, exit at 8, distance 5
    r = R.route(gd, "belt", P(0, 0, "east"), P(12, 0, "east"), world=w)
    assert r["check"]["ok"] is True and r["pairs"] == 1 and r["turns"] == 0


def test_belt_goes_round_a_small_thing_rather_than_under(gd):
    w = world(entities=[{"name": "wooden-chest", "x": 5.5, "y": 0.5}])
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=w)
    # round: 2 belts and 4 turns more; under: a pair (10) for 6 belts
    assert r["pairs"] == 0 and r["turns"] == 4
    assert (5, 0) not in tiles_of(gd, r) and r["check"]["ok"] is True


def test_no_route_names_what_blocks_it(gd):
    # the goal on an island in a lake wider than any underground span
    # the start on an island (tiles -1..1) in a lake 18 tiles wide all round: no
    # underground belt spans it ([x, y, w, h] rectangles)
    rects = [[-20, -20, 41, 19], [-20, 2, 41, 19], [-20, -1, 19, 3], [2, -1, 19, 3]]
    w = world(water={"water": rects})
    r = R.route(gd, "belt", P(0, 0, "east"), P(30, 0, "east"), world=w)
    assert r["error"] == "no_route"
    assert r["blocked_by"].get("water", 0) > 0
    assert r["blocked"] and all(b["by"] for b in r["blocked"])
    assert len(json.dumps(r)) < 3000


def test_a_bad_end_is_refused(gd):
    w = world(water={"water": [[10, 0, 1, 1]]})
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=w)
    assert r["error"] == "bad_end" and "water" in r["detail"]


def test_uncharted_ground_is_never_routed_through_nor_under(gd):
    # chunk (0, 1) (tiles x 0..31, y 32..63) is uncharted: a straight route along row 40
    # would cross it; it goes round through charted chunk (0, 0) instead
    w = world(uncharted=[[0, 1]])
    r = R.route(gd, "belt", P(-3, 40, "east"), P(35, 40, "east"), world=w)
    assert "error" not in r and r["check"]["ok"] is True
    dark = {(x, y) for x in range(32) for y in range(32, 64)}
    assert not (tiles_of(gd, r) & dark)
    for a, b in zip(r["plan"]["entities"], r["plan"]["entities"][1:]):  # nor under it
        if a.get("type") == "input":
            ta, tb = g.tile_of(a["x"], a["y"]), g.tile_of(b["x"], b["y"])
            between = {(x, y) for x in range(min(ta[0], tb[0]), max(ta[0], tb[0]) + 1)
                       for y in range(min(ta[1], tb[1]), max(ta[1], tb[1]) + 1)}
            assert not (between & dark)
    # facing straight into the dark with no way round in the box: no route, and it says why
    r2 = R.route(gd, "belt", P(-1, 40, "east"), P(64, 40, "east"), world=w)
    assert r2["error"] == "no_route" and r2["blocked_by"].get("uncharted")


def test_belt_keeps_off_tiles_other_belts_run_into(gd):
    # a belt at (5, 1) facing north runs into (5, 0): the route must not use that tile
    w = world(entities=[{"name": "transport-belt", "x": 5.5, "y": 1.5, "direction": "north"},
                        {"name": "wooden-chest", "x": 5.5, "y": 2.5}])
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=w)
    assert (5, 0) not in tiles_of(gd, r) and r["check"]["ok"] is True


def test_avoid_plan_and_ore_under_its_drills(gd):
    drill = {"name": "electric-mining-drill", "x": 6.5, "y": 0.5, "direction": "north"}
    ore = world(resources={"iron-ore": [[2, -5, 10, 11]]})
    r = R.route(gd, "belt", P(0, 0, "east"), P(13, 0, "east"), world=ore,
                avoid={"entities": [drill]})
    used = tiles_of(gd, r)
    mined = {(x, y) for x in range(4, 9) for y in range(-2, 3)}  # the 5x5 mining area
    assert not (used & mined)
    allow = R.route(gd, "belt", P(0, 0, "east"), P(13, 0, "east"), world=ore,
                    avoid={"entities": [drill]}, ore="allow")
    assert not (tiles_of(gd, allow) & {(x, y) for x in range(5, 8) for y in range(-1, 2)})
    assert allow["length"] <= r["length"]


def test_typed_undergrounds_carry_items_in_the_flow_estimate(gd):
    trunk = [{"name": "transport-belt", "x": 5.5, "y": y + 0.5, "direction": "south"}
             for y in range(-40, 41)]
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=world(entities=trunk))
    est = flow.estimate(gd, r["plan"], {"0.5,0.5": {"iron-plate": 10}})
    assert sum(est["outputs"].values()) == pytest.approx(10, abs=0.01), est["outputs"]


def test_same_input_same_route_and_small_results(gd):
    w = world(entities=wall(20, -10, 24, 30) + wall(60, -30, 61, 10))
    a = R.route(gd, "belt", P(0, 0, "east"), P(120, 20, "south"), world=w)
    b = R.route(gd, "belt", P(0, 0, "east"), P(120, 20, "south"), world=w)
    assert a == b and "error" not in a
    assert len(json.dumps(a)) < 8000
    assert a["check"]["ok"] is True, a["check"]


def test_belt_start_and_goal_directions_are_kept(gd):
    r = R.route(gd, "belt", P(0, 0, "north"), P(6, 4, "west"), world=world())
    ps = parts(gd, r)
    first = next(p for p in ps if g.tile_of(p["x"], p["y"]) == (0, 0))
    last = next(p for p in ps if g.tile_of(p["x"], p["y"]) == (6, 4))
    assert first["direction"] == "north" and last["direction"] == "west"
    assert r["check"]["ok"] is True


def test_bad_arguments(gd):
    with pytest.raises(ValueError, match="kind"):
        R.route(gd, "rail", P(0, 0), P(1, 0))
    with pytest.raises(ValueError, match="tier"):
        R.route(gd, "belt", P(0, 0), P(1, 0), tier="pipe")
    with pytest.raises(ValueError, match="direction"):
        R.route(gd, "belt", {"x": 0, "y": 0, "direction": "up"}, P(1, 0))
    with pytest.raises(ValueError, match="per side"):
        R.route(gd, "belt", P(0, 0), P(500, 0))


def test_fast_belt_tier_uses_its_own_underground(gd):
    trunk = [{"name": "transport-belt", "x": 5.5, "y": y + 0.5, "direction": "south"}
             for y in range(-40, 41)]
    r = R.route(gd, "belt", P(0, 0, "east"), P(10, 0, "east"), world=world(entities=trunk),
                tier="fast-transport-belt")
    assert set(r["items"]) == {"fast-transport-belt", "fast-underground-belt"}


# ------------------------------------------------------------------ validate's pairing

def U(x, y, d, t=None):
    e = {"name": "underground-belt", "x": x + 0.5, "y": y + 0.5, "direction": d}
    if t:
        e["type"] = t
    return e


def test_validate_pairs_typed_undergrounds_as_measured(gd):
    ok = v.validate(gd, {"entities": [U(4, 0, "east", "output"), U(0, 0, "east", "input")]})
    assert "belt_underground_unpaired" not in ok["counts"]
    # an input in between takes the pair (measured: in 0, in 2, out 4 -> the first unpaired)
    mid = v.validate(gd, {"entities": [U(0, 0, "east", "input"), U(2, 0, "east", "input"),
                                       U(4, 0, "east", "output")]})
    assert mid["counts"]["belt_underground_unpaired"] == 1
    assert "takes the pair" in mid["errors"][0]["msg"]
    # an output with nothing behind it
    lone = v.validate(gd, {"entities": [U(0, 0, "east", "output")]})
    assert "no entrance" in lone["errors"][0]["msg"]
    # an output facing back is no exit (measured: in 0 east, out 2 west -> unpaired)
    back = v.validate(gd, {"entities": [U(0, 0, "east", "input"), U(2, 0, "west", "output"),
                                        U(4, 0, "east", "output")]})
    assert back["counts"]["belt_underground_unpaired"] >= 1
    # another tier in between doesn't count
    fast = dict(U(2, 0, "east", "input"), name="fast-underground-belt")
    other = v.validate(gd, {"entities": [U(0, 0, "east", "input"), fast,
                                         U(4, 0, "east", "output")]})
    assert other["counts"].get("belt_underground_unpaired", 0) == 1  # the fast one alone


def test_validate_reads_the_worlds_underground_types(gd):
    w = world(entities=[{"name": "underground-belt", "x": 0.5, "y": 0.5, "direction": "east",
                         "belt_to_ground_type": "input"}])
    rep = v.validate(gd, {"entities": [U(3, 0, "east", "output"),
                                       {"name": "transport-belt", "x": 4.5, "y": 0.5,
                                        "direction": "east"}]}, w)
    assert "belt_underground_unpaired" not in rep["counts"], rep


# ------------------------------------------------------------------ joining a belt's lane

def iron_line(y=0, x1=-5, x2=15, d="east"):
    return [{"name": "transport-belt", "x": x + 0.5, "y": y + 0.5, "direction": d}
            for x in range(x1, x2)]


@pytest.mark.parametrize("lane,side_y,facing", [("left", -1, "south"), ("right", 1, "north")])
def test_a_join_goal_ends_beside_the_belt_on_the_lanes_side(gd, lane, side_y, facing):
    # an east line along y 0: its left lane is the north side, its right lane the south
    start = P(5, -8, "south") if side_y < 0 else P(5, 8, "north")
    r = R.route(gd, "belt", start, {"join": {"x": 5.5, "y": 0.5}, "lane": lane},
                world=world(entities=iron_line()))
    assert "error" not in r, r
    assert r["joins"] == {"at": {"x": 5.5, "y": 0.5}, "lane": lane, "direction": "east",
                          "from": "north" if side_y < 0 else "south"}
    last = parts(gd, r)
    ends = [p for p in last if g.tile_of(p["x"], p["y"]) == (5, side_y)]
    assert len(ends) == 1 and ends[0]["direction"] == facing
    assert r["check"]["ok"] is True, r["check"]


def test_a_join_from_the_far_side_routes_round_to_the_lanes_side(gd):
    # start south of the line, but the left lane (north side) asked: the route crosses the line
    r = R.route(gd, "belt", P(5, 6, "north"), {"join": {"x": 8.5, "y": 0.5}, "lane": "left"},
                world=world(entities=iron_line()))
    assert "error" not in r, r
    tail = [p for p in parts(gd, r) if g.tile_of(p["x"], p["y"]) == (8, -1)]
    assert tail and tail[0]["direction"] == "south"


def test_a_join_onto_a_line_start_or_an_underground_is_refused(gd):
    with pytest.raises(R.RouteError, match="curve"):
        R.route(gd, "belt", P(-5, -8, "south"), {"join": {"x": -4.5, "y": 0.5}, "lane": "left"},
                world=world(entities=iron_line()))
    ug = [{"name": "underground-belt", "x": 20.5, "y": 0.5, "direction": "east",
           "belt_to_ground_type": "input"}]
    with pytest.raises(R.RouteError, match="plain transport belt"):
        R.route(gd, "belt", P(20, -8, "south"), {"join": {"x": 20.5, "y": 0.5}, "lane": "left"},
                world=world(entities=iron_line() + ug))
    with pytest.raises(R.RouteError, match="no belt"):
        R.route(gd, "belt", P(5, -8, "south"), {"join": {"x": 5.5, "y": 30.5}, "lane": "left"},
                world=world(entities=iron_line()))
    with pytest.raises(R.RouteError, match="lane"):
        R.route(gd, "belt", P(5, -8, "south"), {"join": {"x": 5.5, "y": 0.5}, "lane": "near"},
                world=world(entities=iron_line()))


def test_a_goal_on_a_belt_says_how_to_join_it(gd):
    r = R.route(gd, "belt", P(5, -8, "south"), P(5, 0, "east"), world=world(entities=iron_line()))
    assert r["error"] == "bad_end" and "join" in r["detail"]


# ------------------------------------------------------------------ MCP tool

async def test_route_tool_reads_the_ground_and_returns_the_route(tools, fake_game):
    areas = []

    def tiles(area):
        areas.append(area)
        return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {},
                "entities": [{"name": "transport-belt", "type": "transport-belt", "x": 5.5,
                              "y": y + 0.5, "direction": "south"} for y in range(-40, 41)
                             if area["y1"] <= y < area["y2"] and area["x1"] <= 5 < area["x2"]]}
    fake_game.tiles_fn = tiles
    r = await tools.call("route", {"kind": "belt", "start": P(0, 0, "east"),
                                   "goal": P(10, 0, "east")})
    assert r["status"] == "ok", r
    assert r["pairs"] == 1 and r["check"]["ok"] is True
    assert areas[0]["x1"] == -R.MARGIN and areas[0]["x2"] == 10 + R.MARGIN + 1
    fake_game.tiles_fn = lambda area: {"water": {"water": [[-50, -50, 200, 200]]},
                                       "resources": {}, "obstacles": {}, "cliffs": {},
                                       "entities": {}}
    bad = await tools.call("route", {"kind": "pipe", "start": P(0, 0), "goal": P(10, 0)})
    assert bad["status"] == "error" and bad["reason"] == "bad_end"


@pytest.mark.parametrize("args,match", [
    ({"kind": "rail", "start": P(0, 0), "goal": P(1, 0)}, "kind"),
    ({"kind": "belt", "start": [0, 0], "goal": P(1, 0)}, "start"),
    ({"kind": "belt", "start": P(0, 0, "up"), "goal": P(1, 0)}, "direction"),
    ({"kind": "belt", "start": P(0, 0), "goal": P(900, 0)}, "in parts"),
    ({"kind": "belt", "start": P(0, 0), "goal": P(1, 0), "ore": "maybe"}, "ore"),
])
async def test_route_tool_bad_args(tools, args, match):
    r = await tools.call("route", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and match in r["detail"]


async def test_route_tool_joins_a_belt_by_unit_number(tools, fake_game, run):
    def tiles(area):
        return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {},
                "entities": [{"name": "transport-belt", "type": "transport-belt", "x": x + 0.5,
                              "y": 0.5, "direction": "east"} for x in range(-5, 15)]}
    fake_game.tiles_fn = tiles
    fake_game.entities.append({"name": "transport-belt", "type": "transport-belt",
                               "unit_number": 77, "position": {"x": 5.5, "y": 0.5}})
    r = await tools.call("route", {"kind": "belt", "start": P(5, 8, "north"),
                                   "goal": {"join": 77, "lane": "right"}})
    assert r["status"] == "ok", r
    assert r["joins"]["lane"] == "right" and r["joins"]["from"] == "south"
    bad = await tools.call("route", {"kind": "belt", "start": P(5, 8, "north"),
                                     "goal": {"join": 77, "lane": "middle"}})
    assert bad["status"] == "error" and bad["reason"] == "bad_args"


def test_belt_route_continues_from_existing_belt(gd):
    w = world(entities=[{"name": "transport-belt", "x": 0.5, "y": 0.5, "direction": "north"}])
    r = R.route(gd, "belt", P(0, 0, "north"), P(4, -5, "east"), world=w)
    assert r["check"]["ok"] is True, r["check"]
    assert r["continued_from"] == {"x": 0.5, "y": 0.5}
    assert (0, 0) not in tiles_of(gd, r)
    assert (0, -1) in tiles_of(gd, r)

    r_omit = R.route(gd, "belt", P(0, 0), P(4, -5, "east"), world=w)
    assert r_omit["check"]["ok"] is True and r_omit["continued_from"] == {"x": 0.5, "y": 0.5}

    mismatch = R.route(gd, "belt", P(0, 0, "east"), P(4, -5, "east"), world=w)
    assert mismatch["error"] == "bad_end" and "facing north, not east" in mismatch["detail"]
