"""set_filters / set_splitter / set_requests / insert_modules / remove_modules: the schemas, the
argument checks (a bad call never reaches the game) and the args that go to the game."""
import pytest

from autopilot.tools import ACTION_TOOLS

NEW = ("set_filters", "set_splitter", "set_requests", "insert_modules", "remove_modules")


async def test_schemas_and_groups(tools):
    assert all(t in ACTION_TOOLS for t in NEW)
    listed = {t.name: t for t in await tools.list_tools()}
    for t in NEW:
        sch = listed[t].input_schema
        assert {"unit_number", "why"} <= set(sch["required"]) or t == "insert_modules"
    assert set(listed["set_filters"].input_schema["properties"]) == {
        "unit_number", "items", "mode", "why"}
    assert set(listed["set_splitter"].input_schema["properties"]) == {
        "unit_number", "input_priority", "output_priority", "filter", "why"}
    assert set(listed["insert_modules"].input_schema["required"]) == {"module", "why"}
    assert {"unit_number", "x1", "y1", "x2", "y2", "entity", "recipe", "replace"} <= set(
        listed["insert_modules"].input_schema["properties"])


@pytest.mark.parametrize("tool,args", [
    ("set_filters", {"unit_number": 5, "items": ["coal"]}),                    # no why
    ("set_filters", {"unit_number": 5, "why": "w"}),                           # nothing to set
    ("set_filters", {"unit_number": 5, "items": ["Coal"], "why": "w"}),
    ("set_filters", {"unit_number": 5, "items": ["a"] * 6, "why": "w"}),
    ("set_filters", {"unit_number": 5, "mode": "grey", "why": "w"}),
    ("set_splitter", {"unit_number": 5, "why": "w"}),
    ("set_splitter", {"unit_number": 5, "input_priority": "up", "why": "w"}),
    ("set_splitter", {"unit_number": 5, "filter": "Iron Plate", "why": "w"}),
    ("set_requests", {"unit_number": 5, "why": "w"}),
    ("set_requests", {"unit_number": 5, "requests": [{"item": "coal", "count": 0}], "why": "w"}),
    ("set_requests", {"unit_number": 5, "requests": [{"item": "coal"}], "why": "w"}),
    ("set_requests", {"unit_number": 5, "requests": ["coal"], "why": "w"}),
    ("set_requests", {"unit_number": 5, "request_from_buffers": "yes", "why": "w"}),
    ("insert_modules", {"unit_number": 5, "why": "w"}),
    ("insert_modules", {"unit_number": 5, "module": "speed-module", "count": 0, "why": "w"}),
    ("remove_modules", {"unit_number": 5, "module": "Speed", "why": "w"}),
    ("remove_modules", {"unit_number": 5, "count": True, "why": "w"}),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_args_go_to_the_game(tools, fake_game):
    for k in NEW:
        fake_game.set_outcome(k, "finished", None, ticks=0)
    calls = [
        ("set_filters", {"unit_number": 5, "items": ["coal"], "mode": "whitelist", "why": "w"}),
        ("set_filters", {"unit_number": 5, "items": [], "why": "w"}),
        ("set_splitter", {"unit_number": 6, "output_priority": "left", "filter": "", "why": "w"}),
        ("set_requests", {"unit_number": 7, "requests": [{"item": "coal", "count": 50}],
                          "request_from_buffers": True, "why": "w"}),
        ("insert_modules", {"unit_number": 8, "module": "speed-module", "count": 2, "why": "w"}),
        ("remove_modules", {"unit_number": 8, "why": "w"}),
    ]
    for tool, args in calls:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", r
    assert fake_game.acts == [
        ("set_filters", {"unit_number": 5, "items": ["coal"], "mode": "whitelist"}),
        ("set_filters", {"unit_number": 5, "items": []}),
        ("set_splitter", {"unit_number": 6, "output_priority": "left", "filter": ""}),
        ("set_requests", {"unit_number": 7, "requests": [{"item": "coal", "count": 50}],
                          "request_from_buffers": True}),
        ("insert_modules", {"unit_number": 8, "module": "speed-module", "count": 2}),
        ("remove_modules", {"unit_number": 8}),
    ]
