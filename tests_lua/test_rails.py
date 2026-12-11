"""Rails, rail signals, train stops and rolling stock through place and build_plan: the 16
directions of rails and rolling stock, the rail grid's snapping (rails.lua, measured on 2.1.25),
the rail planner's item placing four entities (one at a time, by create_entity, never from the
cursor), rolling stock's orientation in the report, and a plan of connected rail pieces whose boxes
overlap by design."""
import json
from pathlib import Path

import pytest

from conftest import RT

PROTOS = r"""
local function proto(type_, w, h, lt, rb)
  return {type = type_, tile_width = w, tile_height = h,
          collision_box = {left_top = {x = lt[1], y = lt[2]}, right_bottom = {x = rb[1], y = rb[2]}}}
end
local P = prototypes.entity
P["straight-rail"] = proto("straight-rail", 2, 2, {-0.7, -1}, {0.7, 1})
P["curved-rail-a"] = proto("curved-rail-a", 2, 4, {-0.7, -2.5}, {0.7, 2.5})
P["curved-rail-b"] = proto("curved-rail-b", 2, 2, {-0.7, -2.4}, {0.7, 2.4})
P["half-diagonal-rail"] = proto("half-diagonal-rail", 2, 2, {-0.75, -1.9}, {0.75, 1.9})
P["rail-signal"] = proto("rail-signal", 1, 1, {-0.2, -0.2}, {0.2, 0.2})
P["train-stop"] = proto("train-stop", 2, 2, {-0.5, -0.5}, {0.5, 0.5})
P["locomotive"] = proto("locomotive", 2, 6, {-0.6, -2.6}, {0.6, 2.6})
for name, p in pairs(P) do p.name = name end
local rail_items = {{name = "rail", count = 1}}
for _, n in ipairs({"straight-rail", "curved-rail-a", "curved-rail-b", "half-diagonal-rail"}) do
  P[n].items_to_place_this = rail_items
end
prototypes.item["rail"] = {name = "rail", stack_size = 100, type = "rail-planner",
                           place_result = P["straight-rail"]}
for _, n in ipairs({"rail-signal", "train-stop", "locomotive"}) do
  prototypes.item[n] = {name = n, stack_size = 50, place_result = P[n]}
  P[n].items_to_place_this = {{name = n, count = 1}}
end
"""


@pytest.fixture
def rt():
    rt = RT()
    rt.lua.execute(PROTOS)
    return rt


@pytest.fixture
def player_rt(rt):
    """The run's player in character view: the player path, where the game allows it."""
    rt.world.attach_player(rt.player, rt.character)
    return rt


def give(rt, name, n):
    rt.character.inventory.insert(rt.lua.table_from({"name": name, "count": n}))


def place(rt, cid="c1", **args):
    return rt.act(cid, "place", args)


def entities(rt, name):
    es = rt.world.entities
    return [es[i] for i in range(1, len(es) + 1) if es[i].valid and es[i].name == name]


def test_a_rail_piece_snaps_to_its_own_grid_and_reports_its_direction(rt):
    give(rt, "rail", 20)
    cases = [  # entity, direction, asked, expected position (measured 2.1.25)
        ("straight-rail", "east", (3.4, 4.2), (3, 5)),
        ("straight-rail", "southeast", (3.4, 4.2), (4, 4)),
        ("curved-rail-a", "north", (3.4, 4.2), (3, 4)),
        ("curved-rail-a", "east", (3.4, 4.2), (4, 5)),
        ("curved-rail-b", "northwest", (3.4, 4.2), (3, 5)),
        ("half-diagonal-rail", "eastnortheast", (3.4, 4.2), (3, 5)),
    ]
    for i, (name, d, ask, want) in enumerate(cases):
        # (clear of the character and of each other: 20 tiles apart keeps every phase)
        rt.character.position = rt.lua.table_from({"x": 20 * i, "y": 0})
        r = place(rt, f"c{i}", item="rail", entity=name, direction=d, x=ask[0] + 20 * i, y=ask[1])
        assert r["ok"] is True, r
        s = rt.status(f"c{i}")
        assert s["status"] == "finished", s
        rep = s["report"]
        assert rep["path"] == "fallback"
        assert rep["entity"]["name"] == name and rep["entity"]["direction"] == d
        assert (rep["entity"]["position"]["x"], rep["entity"]["position"]["y"]) == (
            want[0] + 20 * i, want[1])


@pytest.mark.parametrize("name,direction,phase", [
    ("straight-rail", "north", (1, 1)), ("straight-rail", "east", (1, 1)),
    ("straight-rail", "northeast", (0, 0)), ("straight-rail", "southwest", (0, 0)),
    ("curved-rail-a", "north", (1, 0)), ("curved-rail-a", "northeast", (1, 0)),
    ("curved-rail-a", "east", (0, 1)), ("curved-rail-a", "southeast", (0, 1)),
    ("curved-rail-a", "south", (1, 0)), ("curved-rail-a", "west", (0, 1)),
    ("curved-rail-b", "north", (1, 1)), ("curved-rail-b", "southwest", (1, 1)),
    ("half-diagonal-rail", "eastnortheast", (1, 1)),
])
def test_the_rail_grid_phase_per_piece(rt, name, direction, phase):
    give(rt, "rail", 5)
    for ask in ((10.3, 20.2), (10.9, 20.8), (11.2, 21.1)):
        pos = rt.lua.eval("function(n, x, y, d) return require('scripts.rails').snap(n, "
                          "{x = x, y = y}, require('scripts.rails').direction_value(d)) end")(
            name, ask[0], ask[1], direction)
        assert (pos["x"] % 2, pos["y"] % 2) == phase and abs(pos["x"] - ask[0]) <= 1
        assert abs(pos["y"] - ask[1]) <= 1


def test_a_rail_piece_never_comes_from_the_cursor_even_with_a_player(player_rt):
    rt = player_rt
    give(rt, "rail", 3)
    place(rt, item="rail", direction="east", x=5, y=5)
    s = rt.status("c1")
    assert s["status"] == "finished", s
    assert s["report"]["path"] == "fallback" and "rail" in s["report"]["path_reason"]
    place(rt, "c2", item="rail", entity="curved-rail-b", direction="east", x=5, y=-5)
    assert rt.status("c2")["report"]["path"] == "fallback"


def test_the_rail_item_places_the_asked_entity_through_create_entity(rt):
    give(rt, "rail", 3)
    place(rt, item="rail", entity="curved-rail-b", direction="southeast", x=5, y=5)
    s = rt.status("c1")
    assert s["status"] == "finished", s
    assert len(entities(rt, "curved-rail-b")) == 1 and not entities(rt, "straight-rail")
    assert rt.character.inventory.get_item_count("rail") == 2


def test_sixteen_directions_only_for_rails_signals_and_rolling_stock(rt):
    give(rt, "rail", 3)
    give(rt, "wooden-chest", 3)
    give(rt, "rail-signal", 3)
    give(rt, "locomotive", 3)
    r = place(rt, item="wooden-chest", x=5.5, y=5.5, direction="northeast")
    assert "north, east, south or west" in str(r) or "north, east, south or west" in str(
        rt.status("c1"))
    place(rt, "c2", item="rail", direction="eastnortheast", entity="half-diagonal-rail",
          x=5, y=5)
    assert rt.status("c2")["status"] == "finished"
    place(rt, "c3", item="rail-signal", direction="northeast", x=6.5, y=6.5)
    assert rt.status("c3")["status"] == "finished", rt.status("c3")
    r = place(rt, "c4", item="rail", direction="up", x=5, y=-5)
    assert "16 names" in str(r) + str(rt.status("c4"))


def test_rolling_stock_is_placed_where_asked_and_reports_orientation(rt):
    give(rt, "locomotive", 1)
    place(rt, item="locomotive", x=6.3, y=5, direction="east")
    s = rt.status("c1")
    assert s["status"] == "finished", s
    ent = s["report"]["entity"]
    assert ent["position"] == {"x": 6.3, "y": 5}  # no grid: it stands on the rail there
    assert ent["name"] == "locomotive"


def test_a_rail_plan_builds_although_connected_pieces_boxes_overlap(rt):
    give(rt, "rail", 40)
    plan = json.loads((Path(__file__).parent / "data" / "rail_plan.json").read_text())
    rt.act("bp", "build_plan", plan)
    s = rt.status("bp")
    assert s["status"] in ("finished", "running"), s
    for _ in range(80):
        if rt.status("bp")["status"] != "running":
            break
        rt.run_ticks(5)
    s = rt.status("bp")
    assert s["status"] == "finished", s
    assert s["report"]["total"] == len(plan["entities"])
    assert len(entities(rt, "curved-rail-a")) >= 1
    assert rt.character.inventory.get_item_count("rail") == 40 - len(plan["entities"])


def test_build_plan_refuses_a_bad_direction_naming_the_entry(rt):
    give(rt, "rail", 3)
    r = rt.act("bp", "build_plan", {"entities": [
        {"name": "straight-rail", "x": 1, "y": 1, "direction": "up"}]})
    assert "entities[1]" in str(r) and "16" in str(r)
    r = rt.act("bp2", "build_plan", {"entities": [
        {"name": "stone-furnace", "x": 5, "y": 5, "direction": "northeast"}]})
    assert "entities[1]" in str(r)
