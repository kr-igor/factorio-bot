"""Geometry helpers and tiling (planning/geometry.py) on the 2.1.25 snapshot, against the offsets
measured in the game (observe.lua: an inserter facing north at (3.5, 4.5) picks up at (3.5, 3.5)
and drops at (3.5, 5.7); facing east at (5.5, 4.5) picks up at (6.5, 4.5) and drops at
(4.3, 4.5); a burner drill at (24, 24) drops at (23.65, 22.7) / (25.3, 23.65) / (24.35, 25.3) /
(22.7, 24.35) facing north / east / south / west) and the game's snapping (honesty.snap: odd
size -> tile centre, even -> tile corner), and the MCP tools where / plan_transform / plan_tile /
plan_footprint over FakeGame. Plans here are test-author fixtures; Claude never sees them."""
import json
from pathlib import Path

import pytest

from autopilot.planning import geometry as g
from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def _xy(p) -> tuple:
    return (p["x"], p["y"])


def _norm(plan: dict) -> dict:
    """A plan with default directions written out (north is the default either way)."""
    return {"entities": [{**e, "direction": e.get("direction", "north")}
                         for e in plan.get("entities", [])],
            "lines": plan.get("lines", [])}


def _size(r) -> int:
    return len(json.dumps(r, separators=(",", ":")))


# ------------------------------------------------------------------ the plan's cases

def test_every_entity_rotated_four_times_returns_to_itself(gd):
    assert len(gd.entities) == 125
    for name, proto in gd.entities.items():
        for d in g.DIRECTIONS:
            x, y = g.snap(gd, name, 3.3, -7.6, d)
            plan = {"entities": [{"name": name, "x": x, "y": y, "direction": d}]}
            p = plan
            seen = []
            for _ in range(4):
                p = g.transform(gd, p, rotate=90)
                seen.append(p["entities"][0]["direction"])
                # the turned entity covers the same number of tiles, its size turned
                w, h = g.size_facing(proto, p["entities"][0]["direction"])
                where = g.where(gd, name, p["entities"][0]["x"], p["entities"][0]["y"],
                                p["entities"][0]["direction"])
                assert where["size"] == [w, h]
            assert _norm(p) == _norm(plan), name
            assert seen == [g.turn(d, i) for i in (1, 2, 3, 4)]


def test_inserter_north_at_half_picks_behind_and_drops_ahead(gd):
    w = g.where(gd, "inserter", 0.5, 0.5, "north")
    assert _xy(w["pickup_tile"]) == (0.5, -0.5)
    assert _xy(w["drop_tile"]) == (0.5, 1.5)


@pytest.mark.parametrize("name,x,y,d,pickup,drop", [
    # measured on 2.1.25 (observe.lua)
    ("inserter", 3.5, 4.5, "north", (3.5, 3.5), (3.5, 5.7)),
    ("inserter", 5.5, 4.5, "east", (6.5, 4.5), (4.3, 4.5)),
    # the same vectors turned clockwise
    ("inserter", 3.5, 4.5, "south", (3.5, 5.5), (3.5, 3.3)),
    ("inserter", 3.5, 4.5, "west", (2.5, 4.5), (4.7, 4.5)),
    ("long-handed-inserter", 0.5, 0.5, "north", (0.5, -1.5), (0.5, 2.7)),
])
def test_inserter_offsets_match_the_game(gd, name, x, y, d, pickup, drop):
    w = g.where(gd, name, x, y, d)
    assert _xy(w["pickup_position"]) == pytest.approx(pickup)
    assert _xy(w["drop_position"]) == pytest.approx(drop)


@pytest.mark.parametrize("d,drop,drop_tile", [
    ("north", (23.65, 22.7), (23.5, 22.5)),
    ("east", (25.3, 23.65), (25.5, 23.5)),
    ("south", (24.35, 25.3), (24.5, 25.5)),
    ("west", (22.7, 24.35), (22.5, 24.5)),
])
def test_burner_drill_drops_where_the_game_measured(gd, d, drop, drop_tile):
    w = g.where(gd, "burner-mining-drill", 24, 24, d)
    assert _xy(w["position"]) == (24, 24)
    assert _xy(w["drop_position"]) == pytest.approx(drop)
    assert _xy(w["drop_tile"]) == drop_tile
    assert w["mining_area"] == {"x1": 23, "y1": 23, "x2": 25, "y2": 25}  # its own 2x2


def test_electric_drill_mines_5x5_and_drops_ahead(gd):
    w = g.where(gd, "electric-mining-drill", 0.5, 0.5, "north")
    assert w["tiles"] == {"x1": -1, "y1": -1, "x2": 2, "y2": 2}
    assert w["mining_area"] == {"x1": -2, "y1": -2, "x2": 3, "y2": 3}
    assert _xy(w["drop_tile"]) == (0.5, -1.5)  # the tile just north of the drill
    e = g.where(gd, "electric-mining-drill", 0.5, 0.5, "east")
    assert _xy(e["drop_tile"]) == (2.5, 0.5)
    assert len(w["fluid_connections"]) == 3  # west, east, south sides facing north


@pytest.mark.parametrize("d,size,tiles", [
    ("north", [3, 5], {"x1": -1, "y1": -2, "x2": 2, "y2": 3}),
    ("south", [3, 5], {"x1": -1, "y1": -2, "x2": 2, "y2": 3}),
    ("east", [5, 3], {"x1": -2, "y1": -1, "x2": 3, "y2": 2}),
    ("west", [5, 3], {"x1": -2, "y1": -1, "x2": 3, "y2": 2}),
])
def test_steam_engine_footprint_by_direction(gd, d, size, tiles):
    w = g.where(gd, "steam-engine", 0.2, 0.9, d)
    assert _xy(w["position"]) == (0.5, 0.5)  # odd both ways: tile centre
    assert w["size"] == size and w["tiles"] == tiles
    fp = g.footprint(gd, {"name": "steam-engine", "x": 0.5, "y": 0.5, "direction": d})
    assert len(fp) == 15 and len(set(fp)) == 15
    # the engine's two pipe connections sit on its two short ends, facing out
    ends = sorted(c["direction"] for c in w["fluid_connections"])
    assert ends == sorted([d, g.opposite(d)])


# ------------------------------------------------------------------ conventions

@pytest.mark.parametrize("name,x,y,d,pos", [
    ("stone-furnace", 0.3, 0.7, "north", (0, 1)),          # 2x2: nearest corner
    ("stone-furnace", 0.49, 0.51, "north", (0, 1)),
    ("assembling-machine-2", 0.3, 0.7, "north", (0.5, 0.5)),  # 3x3: centre of the tile
    ("assembling-machine-2", -0.1, 2.0, "north", (-0.5, 2.5)),
    ("transport-belt", 7.9, -3.2, "east", (7.5, -3.5)),
    ("boiler", 0.3, 0.7, "north", (0.5, 1)),               # 3 wide (centre), 2 tall (corner)
    ("boiler", 0.3, 0.7, "east", (0, 0.5)),                # turned: 2 wide, 3 tall
    ("splitter", 0.3, 0.3, "north", (0, 0.5)),
    ("splitter", 0.3, 0.3, "east", (0.5, 0)),
])
def test_snapping_follows_the_game(gd, name, x, y, d, pos):
    assert g.snap(gd, name, x, y, d) == pytest.approx(pos)


def test_boiler_fluid_connections_by_direction(gd):
    w = g.where(gd, "boiler", 0.5, 0, "north")
    assert w["tiles"] == {"x1": -1, "y1": -1, "x2": 2, "y2": 1}
    conns = {(c["direction"], c.get("filter")): c for c in w["fluid_connections"]}
    assert _xy(conns[("west", "water")]["target"]) == (-1.5, 0.5)
    assert _xy(conns[("east", "water")]["target"]) == (2.5, 0.5)
    steam = conns[("north", "steam")]
    assert _xy(steam["position"]) == (0.5, -0.5) and _xy(steam["target"]) == (0.5, -1.5)
    assert steam["flow"] == "output"
    e = g.where(gd, "boiler", 0, 0.5, "east")
    steam = next(c for c in e["fluid_connections"] if c.get("filter") == "steam")
    assert steam["direction"] == "east" and _xy(steam["target"]) == (1.5, 0.5)


def test_offshore_pump_footprint_is_every_tile_its_box_reaches(gd):
    fp = g.footprint(gd, {"name": "offshore-pump", "x": 0.5, "y": 0.5})
    assert sorted(fp) == [(x, y) for x in (-1, 0, 1) for y in (-1, 0)]


def test_pole_supply_area_and_reach(gd):
    w = g.where(gd, "small-electric-pole", 0.5, 0.5)
    assert w["supply_area"] == {"x1": -2, "y1": -2, "x2": 3, "y2": 3}
    assert w["wire_reach"] == 7.5
    m = g.where(gd, "medium-electric-pole", 0.5, 0.5)
    assert m["supply_area"] == {"x1": -3, "y1": -3, "x2": 4, "y2": 4}  # 3.5: 7x7
    assert m["wire_reach"] == 9


def test_pipe_to_ground_and_underground_belt(gd):
    w = g.where(gd, "pipe-to-ground", 0.5, 0.5, "east")
    by_type = {c["type"]: c for c in w["fluid_connections"]}
    assert by_type["normal"]["direction"] == "east"
    assert by_type["underground"]["direction"] == "west"
    assert by_type["underground"]["max_distance"] == 10
    u = g.where(gd, "underground-belt", 0.5, 0.5, "south")
    assert u["max_underground_distance"] == 5
    assert [_xy(t) for t in u["next_tiles"]] == [(0.5, 1.5)]


def test_unknown_entity_and_direction_are_refused(gd):
    with pytest.raises(ValueError, match="no placeable entity"):
        g.where(gd, "iron-plate", 0, 0)
    with pytest.raises(ValueError, match="direction"):
        g.where(gd, "inserter", 0, 0, "up")


# ------------------------------------------------------------------ plans

# a small test-author fixture: a furnace column fed by inserters from a belt, with a pole
MODULE = {"entities": [
    {"name": "transport-belt", "x": 0.5, "y": 0.5, "direction": "south"},
    {"name": "transport-belt", "x": 0.5, "y": 1.5, "direction": "south"},
    {"name": "transport-belt", "x": 0.5, "y": 2.5, "direction": "south"},
    {"name": "inserter", "x": 1.5, "y": 1.5, "direction": "west"},
    {"name": "stone-furnace", "x": 3, "y": 2},
    {"name": "small-electric-pole", "x": 1.5, "y": 0.5},
]}


def test_bbox_and_area(gd):
    a = g.area(gd, MODULE)
    assert a["bbox"] == {"x1": 0, "y1": 0, "x2": 4, "y2": 3}
    assert (a["width"], a["height"], a["area"]) == (4, 3, 12)
    assert a["covered"] == 3 + 1 + 4 + 1 and a["entities"] == 6
    assert a["names"]["transport-belt"] == 3
    assert g.bbox(gd, MODULE) == a["bbox"]
    assert g.area(gd, {"entities": []})["area"] == 0


def test_transform_moves_by_whole_tiles(gd):
    p = g.transform(gd, MODULE, dx=10, dy=-4)
    assert [(_xy(e)) for e in p["entities"]] == [(e["x"] + 10, e["y"] - 4)
                                                 for e in MODULE["entities"]]
    assert [e.get("direction") for e in p["entities"]] == \
        [e.get("direction") for e in MODULE["entities"]]
    with pytest.raises(ValueError):
        g.transform(gd, MODULE, dx=0.5)
    with pytest.raises(ValueError):
        g.transform(gd, MODULE, rotate=45)


def test_rotation_is_in_place_and_turns_the_parts_together(gd):
    p = g.transform(gd, MODULE, rotate=90)
    assert g.bbox(gd, p) == {"x1": 0, "y1": 0, "x2": 3, "y2": 4}  # NW corner kept
    by_name = {e["name"]: e for e in p["entities"]}
    ins = by_name["inserter"]
    assert ins["direction"] == "north"
    belts = [e for e in p["entities"] if e["name"] == "transport-belt"]
    assert {e["direction"] for e in belts} == {"west"}
    # the inserter still picks up from a belt and drops into the furnace
    w = g.where(gd, "inserter", ins["x"], ins["y"], ins["direction"])
    belt_tiles = {g.tile_of(e["x"], e["y"]) for e in belts}
    furnace = g.footprint(gd, by_name["stone-furnace"])
    assert g.tile_of(*_xy(w["pickup_tile"])) in belt_tiles
    assert g.tile_of(*_xy(w["drop_tile"])) in furnace
    assert "direction" not in g.transform(gd, {"entities": [{"name": "stone-furnace", "x": 0,
                                                              "y": 0}]}, rotate=0)["entities"][0]


def test_mirror_flips_east_and_west_and_warns_on_asymmetric_buildings(gd):
    p = g.transform(gd, MODULE, mirror=True)
    assert g.bbox(gd, p) == g.bbox(gd, MODULE)
    ins = next(e for e in p["entities"] if e["name"] == "inserter")
    assert ins["direction"] == "east" and _xy(ins) == (2.5, 1.5)
    assert g.mirror_warnings(gd, MODULE) == []
    drill = {"entities": [{"name": "burner-mining-drill", "x": 24, "y": 24},
                          {"name": "electric-mining-drill", "x": 0.5, "y": 0.5}]}
    warns = g.mirror_warnings(gd, drill)
    assert [w["ref"] for w in warns] == ["entities[1]"] and warns[0]["what"] == ["drop"]


def test_transform_keeps_other_keys_and_moves_lines(gd):
    plan = {"entities": [{"name": "underground-belt", "x": 0.5, "y": 0.5, "direction": "east",
                          "type": "input", "item": "underground-belt"}],
            "lines": [{"item": "transport-belt", "from": {"x": 0.5, "y": 1.5},
                       "to": {"x": 4.5, "y": 1.5}}]}
    p = g.transform(gd, plan, rotate=90)
    u = p["entities"][0]
    assert u["type"] == "input" and u["item"] == "underground-belt"
    assert u["direction"] == "south"
    line = p["lines"][0]
    assert "direction" not in line and line["from"]["y"] < line["to"]["y"]  # flows south
    parts = [q for q in g._parts(gd, p) if q["ref"] == "lines[1]"]
    assert {q["direction"] for q in parts} == {"south"} and len(parts) == 5


def test_tile_three_copies_and_no_overlap_when_dx_is_the_width(gd):
    width = g.area(gd, MODULE)["width"]
    p = g.tile(gd, MODULE, 3, width, 0)
    assert len(p["entities"]) == 3 * len(MODULE["entities"])
    tiles = [t for q in g._parts(gd, p) for t in q["tiles"]]
    assert len(tiles) == len(set(tiles))
    assert g.tiles_cleanly(gd, MODULE, width, 0)["ok"] is True
    bad = g.tiles_cleanly(gd, MODULE, width - 1, 0)
    assert bad["ok"] is False and bad["overlaps_count"] >= 1
    assert bad["overlaps"][0]["copy1"].startswith("entities[")


def test_seam_trunk_belt_joins_or_shows_a_gap(gd):
    height = g.area(gd, MODULE)["height"]
    seam = g.tiles_cleanly(gd, MODULE, 0, height)  # copies stacked southwards
    assert seam["ok"]
    assert [(b["ref"], b["meets"]["ref"], b["join"]) for b in seam["belts"]] == \
        [("entities[3]", "entities[1]", "straight")]
    assert seam["gaps"] == []
    off = g.tiles_cleanly(gd, MODULE, 1, height)  # one tile east: the trunk misses
    assert off["belts"] == [] and off["gaps_count"] == 1
    assert off["gaps"][0]["ref"] == "entities[3]"
    side = g.tiles_cleanly(gd, {"entities": [
        {"name": "transport-belt", "x": 0.5, "y": 0.5, "direction": "east"},
        {"name": "transport-belt", "x": 1.5, "y": 1.5, "direction": "north"}]}, 1, 0)
    joins = {(b["copy"], b["ref"], b["meets"]["ref"]): b["join"] for b in side["belts"]}
    assert joins == {(1, "entities[1]", "entities[1]"): "straight",
                     (1, "entities[2]", "entities[1]"): "side"}
    head = g.tiles_cleanly(gd, {"entities": [
        {"name": "transport-belt", "x": 2.5, "y": 0.5, "direction": "east"},
        {"name": "transport-belt", "x": 0.5, "y": 0.5, "direction": "west"}]}, 3, 0)
    assert [b["join"] for b in head["belts"]] == ["head_on", "head_on"]
    blocked = g.tiles_cleanly(gd, {"entities": [
        {"name": "transport-belt", "x": 2.5, "y": 0.5, "direction": "east"},
        {"name": "wooden-chest", "x": 0.5, "y": 0.5}]}, 3, 0)
    assert [b["join"] for b in blocked["belts"]] == ["blocked"]


def test_seam_poles_and_pipes(gd):
    seam = g.tiles_cleanly(gd, MODULE, 0, 3)
    assert seam["poles"]["pairs_in_reach"] == 1
    assert seam["poles"]["nearest"]["distance"] == 3
    far = g.tiles_cleanly(gd, MODULE, 0, 8)
    assert far["poles"]["pairs_in_reach"] == 0 and far["poles"]["nearest"]["in_reach"] is False
    pipe = {"entities": [{"name": "pipe", "x": 0.5, "y": 0.5}]}
    s = g.tiles_cleanly(gd, pipe, 1, 0)
    assert s["pipes_count"] == 2 and all(p["connected"] for p in s["pipes"])
    # a boiler's water side against a steam engine's end: they touch, no connection back
    s2 = g.tiles_cleanly(gd, {"entities": [{"name": "steam-engine", "x": 0.5, "y": 0.5,
                                            "direction": "east"}]}, 5, 0)
    assert s2["pipes_count"] == 2 and all(p["connected"] for p in s2["pipes"])
    s3 = g.tiles_cleanly(gd, {"entities": [{"name": "steam-engine", "x": 0.5, "y": 0.5}]}, 3, 0)
    assert s3["pipes_count"] == 0


def test_same_input_same_output_and_small_results(gd):
    a = g.tiles_cleanly(gd, MODULE, 0, 3)
    b = g.tiles_cleanly(gd, MODULE, 0, 3)
    assert a == b and _size(a) < 8000
    big = g.tile(gd, MODULE, 40, 0, 1)  # stacked on itself: many overlaps, lists capped
    rep = g.tiles_cleanly(gd, big, 0, 1)
    assert rep["overlaps_count"] > g.LIST_CAP and len(rep["overlaps"]) == g.LIST_CAP
    assert _size(rep) < 8000
    assert _size(g.where(gd, "electric-mining-drill", 0.5, 0.5)) < 8000


# ------------------------------------------------------------------ MCP tools

async def test_where_tool_fetches_the_dump_and_logs(tools, run, fake_game):
    r = await tools.call("where", {"name": "inserter", "x": 0.5, "y": 0.5})
    assert r["status"] == "ok" and _xy(r["drop_tile"]) == (0.5, 1.5)
    assert fake_game.dump_calls == 3
    calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
    assert calls[-1]["tool"] == "where" and calls[-1]["why"] is None


async def test_plan_tools(tools):
    r = await tools.call("plan_tile", {"plan": MODULE, "copies": 3, "dx": 4, "dy": 0})
    assert r["status"] == "ok" and len(r["plan"]["entities"]) == 18
    assert r["seam"]["ok"] and r["footprint"]["width"] == 12
    t = await tools.call("plan_transform", {"plan": MODULE, "rotate": 180, "dx": 2})
    assert t["status"] == "ok" and t["footprint"]["bbox"]["x1"] == 2
    m = await tools.call("plan_transform", {"plan": {"entities": [
        {"name": "burner-mining-drill", "x": 0, "y": 0}]}, "mirror": True})
    assert m["mirror_warnings"][0]["what"] == ["drop"]
    f = await tools.call("plan_footprint", {"plan": MODULE})
    assert f["status"] == "ok" and f["area"] == 12


@pytest.mark.parametrize("tool,args,match", [
    ("where", {"name": "iron-plate", "x": 0, "y": 0}, "no placeable entity"),
    ("where", {"name": "inserter", "x": "1", "y": 0}, "finite number"),
    ("where", {"name": "inserter", "x": 0, "y": 0, "direction": "up"}, "direction"),
    ("plan_transform", {"plan": MODULE, "rotate": 45}, "rotate"),
    ("plan_transform", {"plan": MODULE, "dx": 0.5}, "dx"),
    ("plan_transform", {"plan": MODULE, "mirror": "yes"}, "mirror"),
    ("plan_transform", {"plan": {"entities": [{"name": "inserter", "x": 0}]}}, "entities"),
    ("plan_transform", {"plan": {"stuff": []}}, "plan must be"),
    ("plan_tile", {"plan": MODULE, "copies": 0, "dx": 4, "dy": 0}, "copies"),
    ("plan_tile", {"plan": MODULE, "copies": 2, "dx": 0, "dy": 0}, "stack"),
    ("plan_tile", {"plan": {"entities": MODULE["entities"] * 2}, "copies": 30, "dx": 0,
                   "dy": 9}, "300"),
    ("plan_footprint", {"plan": {"entities": []}}, "no entities"),
])
async def test_plan_tools_bad_args(tools, tool, args, match):
    r = await tools.call(tool, args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert match in r["detail"]
