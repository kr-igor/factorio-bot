"""set_train_stop / set_schedule / trains / rail_line, and the 16 directions of rails: the schemas,
the argument checks (a bad call never reaches the game), the args that go to the game, the reads
(empty lists and maps as the mod's JSON writes them), and rail_line over FakeGame."""
import pytest

from autopilot.planning import rail as R
from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS


async def test_schemas_and_groups(tools):
    assert "set_train_stop" in ACTION_TOOLS and "set_schedule" in ACTION_TOOLS
    assert "trains" in OBSERVATION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed["set_train_stop"].input_schema["properties"]) == {
        "unit_number", "name", "limit", "why"}
    assert set(listed["set_schedule"].input_schema["required"]) == {
        "unit_number", "records", "why"}
    assert "why" not in listed["trains"].input_schema["properties"]
    assert set(listed["rail_line"].input_schema["required"]) == {"start", "goal"}


WAIT_FULL = [{"station": "A", "wait": [{"type": "full"}]}]


@pytest.mark.parametrize("tool,args", [
    ("set_train_stop", {"unit_number": 5, "name": "A"}),                      # no why
    ("set_train_stop", {"unit_number": 5, "why": "w"}),                       # nothing to set
    ("set_train_stop", {"unit_number": 5, "name": "", "why": "w"}),
    ("set_train_stop", {"unit_number": 5, "limit": -2, "why": "w"}),
    ("set_train_stop", {"unit_number": 5, "limit": 1.5, "why": "w"}),
    ("set_schedule", {"unit_number": 5, "why": "w"}),                         # no records
    ("set_schedule", {"unit_number": 5, "records": "A", "why": "w"}),
    ("set_schedule", {"unit_number": 5, "records": [{"wait": []}], "why": "w"}),
    ("set_schedule", {"unit_number": 5, "records": [{"station": ""}], "why": "w"}),
    ("set_schedule", {"unit_number": 5, "records": [{"station": "A", "x": 1}], "why": "w"}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "sleep"}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "time"}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "time", "seconds": -1}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "full", "seconds": 1}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "item_count",
                                                             "item": "Coal", "count": 1}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "item_count",
                                                             "item": "coal", "count": 1,
                                                             "comparator": "~"}]}]}),
    ("set_schedule", {"unit_number": 5, "why": "w",
                      "records": [{"station": "A", "wait": [{"type": "full",
                                                             "compare": "xor"}]}]}),
    ("set_schedule", {"unit_number": 5, "records": WAIT_FULL, "mode": "fast", "why": "w"}),
    ("set_schedule", {"unit_number": 5, "records": WAIT_FULL, "go_to": 2, "why": "w"}),
    ("place", {"item": "rail", "x": 1, "y": 1, "direction": "up", "why": "w"}),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_args_go_to_the_game(tools, fake_game):
    for k in ("set_train_stop", "set_schedule", "place"):
        fake_game.set_outcome(k, "finished", None, ticks=0)
    waits = [{"type": "time", "seconds": 5, "compare": "or"},
             {"type": "item_count", "item": "coal", "count": 10, "comparator": "<="},
             {"type": "fluid_count", "fluid": "water", "count": 100}]
    calls = [
        ("set_train_stop", {"unit_number": 5, "name": "Iron", "limit": 2, "why": "w"}),
        ("set_train_stop", {"unit_number": 5, "limit": -1, "why": "w"}),
        ("set_schedule", {"unit_number": 6, "why": "w", "mode": "manual", "go_to": 2,
                          "records": [{"station": "Iron", "wait": waits}, {"station": "Plate"}]}),
        ("set_schedule", {"unit_number": 6, "records": [], "why": "w"}),
        ("place", {"item": "rail", "x": 5, "y": 7, "direction": "eastnortheast",
                   "entity": "half-diagonal-rail", "why": "w"}),
    ]
    for tool, args in calls:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", r
    assert fake_game.acts == [
        ("set_train_stop", {"unit_number": 5, "name": "Iron", "limit": 2}),
        ("set_train_stop", {"unit_number": 5, "limit": -1}),
        ("set_schedule", {"unit_number": 6, "mode": "manual", "go_to": 2, "records": [
            {"station": "Iron", "wait": [
                {"type": "time", "seconds": 5, "compare": "or"},
                {"type": "item_count", "item": "coal", "count": 10, "comparator": "<="},
                {"type": "fluid_count", "fluid": "water", "count": 100, "comparator": ">="}]},
            {"station": "Plate"}]}),
        ("set_schedule", {"unit_number": 6, "records": []}),
        ("place", {"item": "rail", "x": 5, "y": 7, "direction": "eastnortheast",
                   "entity": "half-diagonal-rail"}),
    ]


async def test_trains_reads_with_empty_lists_restored(tools, fake_game):
    fake_game.trains_reply = {
        "trains": [{"id": 4, "state": "wait_station", "manual": False, "station": "Iron",
                    "speed": 0, "locomotives": {}, "carriages": 2, "cargo": {"items": {}},
                    "fuel": {"coal": 5},
                    "schedule": {"current": 1, "records": [{"station": "Iron", "wait": {}}]}}],
        "stops": {}, "train_count": 1, "stop_count": 0, "states": {"wait_station": 1}}
    r = await tools.call("trains", {"station": "Iron", "limit": 5})
    assert r["status"] == "ok", r
    t = r["trains"][0]
    assert t["locomotives"] == [] and t["schedule"]["records"][0]["wait"] == []
    assert r["stops"] == []
    assert fake_game.trains_calls == [{"station": "Iron", "limit": 5}]


@pytest.mark.parametrize("args", [{"id": 0}, {"unit_number": "a"}, {"limit": True},
                                  {"station": ""}])
async def test_trains_bad_args(tools, args):
    r = await tools.call("trains", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"


async def test_rail_line_tool_reads_the_ground_and_returns_the_plan(tools, fake_game):
    areas = []

    def tiles(area):
        areas.append(area)
        return {"water": {}, "resources": {}, "obstacles": {}, "cliffs": {}, "entities": {}}
    fake_game.tiles_fn = tiles
    r = await tools.call("rail_line", {"start": {"x": 0, "y": 1, "direction": "east"},
                                       "goal": {"x": 40, "y": 1}})
    assert r["status"] == "ok", r
    assert r["pieces"] == 20 and r["end"]["direction"] == "east"
    assert areas[0]["x1"] == -R.MARGIN
    fake_game.tiles_fn = lambda area: {"water": {"water": [[-60, -60, 300, 300]]},
                                       "resources": {}, "obstacles": {}, "cliffs": {},
                                       "entities": {}}
    bad = await tools.call("rail_line", {"start": {"x": 0, "y": 1, "direction": "east"},
                                         "goal": {"x": 40, "y": 1}})
    assert bad["status"] == "error" and bad["reason"] == "no_route" and bad["blocked"]


@pytest.mark.parametrize("args,match", [
    ({"start": {"x": 0, "y": 0}, "goal": {"x": 5, "y": 0}}, "start.direction"),
    ({"start": {"x": 0, "y": 0, "direction": "up"}, "goal": {"x": 5, "y": 0}}, "direction"),
    ({"start": {"x": 0, "y": "a", "direction": "east"}, "goal": {"x": 5, "y": 0}}, "numbers"),
    ({"start": {"x": 0, "y": 0, "direction": "east"}, "goal": {"x": 900, "y": 0}}, "in parts"),
    ({"start": {"x": 0, "y": 0, "direction": "east"}, "goal": 5}, "goal"),
])
async def test_rail_line_bad_args(tools, args, match):
    r = await tools.call("rail_line", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and match in r["detail"]
