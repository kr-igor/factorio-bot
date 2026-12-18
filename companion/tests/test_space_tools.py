"""rocket_silo / platform_* / landing_pad_requests / rocket_silos / platforms / landing_pad: the
schemas, the argument checks (a bad call never reaches the game), the args that go to the game and
the reads (empty lists and maps as the mod's JSON writes them) over FakeGame."""
import pytest

from autopilot import space_args
from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS

ACTIONS = ("rocket_silo", "platform_create", "platform_schedule", "platform_requests",
           "landing_pad_requests", "platform_build")
READS = ("rocket_silos", "platforms", "landing_pad")


async def test_schemas_and_groups(tools):
    assert set(ACTIONS) <= set(ACTION_TOOLS) and set(READS) <= set(OBSERVATION_TOOLS)
    listed = {t.name: t for t in await tools.list_tools()}
    for name in ACTIONS:
        assert "why" in listed[name].input_schema["required"], name
    for name in READS:
        assert "why" not in listed[name].input_schema.get("properties", {}), name
    assert set(listed["platform_schedule"].input_schema["required"]) == {"platform", "why"}
    assert set(listed["rocket_silo"].input_schema["properties"]) == {
        "unit_number", "auto_launch", "transitional_requests", "load", "unload", "launch", "platform",
        "surface", "why"}


WAIT = [{"station": "vulcanus", "wait": [{"type": "time", "seconds": 5}]}]


@pytest.mark.parametrize("tool,args", [
    ("rocket_silo", {"unit_number": 5, "why": "w"}),                           # nothing to do
    ("rocket_silo", {"unit_number": 5, "launch": "yes", "why": "w"}),
    ("rocket_silo", {"unit_number": 5, "load": [{"item": "coal", "count": 0}], "why": "w"}),
    ("rocket_silo", {"unit_number": 5, "load": [{"item": "Coal", "count": 1}], "why": "w"}),
    ("platform_create", {"planet": "Nauvis", "why": "w"}),
    ("platform_create", {"planet": "nauvis", "name": "", "why": "w"}),
    ("platform_schedule", {"platform": "A", "why": "w"}),
    ("platform_schedule", {"platform": 0, "records": [], "why": "w"}),
    ("platform_schedule", {"platform": "A", "records": [{"station": ""}], "why": "w"}),
    ("platform_schedule", {"platform": "A", "why": "w",
                           "records": [{"station": "nauvis", "wait": [{"type": "sleep"}]}]}),
    ("platform_schedule", {"platform": "A", "why": "w",
                           "records": [{"station": "nauvis", "wait": [{"type": "time"}]}]}),
    ("platform_schedule", {"platform": "A", "why": "w", "records": [{"station": "nauvis",
                           "wait": [{"type": "damage_taken", "damage": 0}]}]}),
    ("platform_schedule", {"platform": "A", "records": WAIT, "go_to": 0, "why": "w"}),
    ("platform_requests", {"platform": "A", "why": "w"}),
    ("platform_requests", {"platform": "A", "requests": [{"item": "coal"}], "why": "w"}),
    ("landing_pad_requests", {"unit_number": 5, "why": "w"}),
    ("platform_build", {"platform": "A", "why": "w"}),
    ("platform_build", {"platform": "A", "tiles": [{"x": 1.5, "y": 2}], "why": "w"}),
    ("platform_build", {"platform": "A", "tiles": [{"x1": 1, "y1": 2}], "why": "w"}),
    ("platform_build", {"platform": "A", "why": "w",
                        "entities": [{"name": "wooden-chest", "x": 1, "y": 1, "direction": "up"}]}),
    ("platforms", {"index": 0}),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") in ("bad_args", "why_required"), r
    assert len(fake_game.received) == received


async def test_args_go_to_the_game(tools, fake_game):
    for k in ACTIONS:
        fake_game.set_outcome(k, "finished", None, ticks=0)
    calls = [
        ("rocket_silo", {"unit_number": 5, "auto_launch": False, "load": [
            {"item": "space-platform-starter-pack", "count": 1}], "launch": True, "why": "w"}),
        ("platform_create", {"planet": "nauvis", "name": "Alpha", "why": "w"}),
        ("platform_schedule", {"platform": "Alpha", "why": "w", "paused": False, "go_to": 1,
                               "records": [{"station": "vulcanus", "unload": False, "wait": [
                                   {"type": "time", "seconds": 5, "compare": "or"},
                                   {"type": "item_count", "item": "coal", "count": 3},
                                   {"type": "damage_taken", "damage": 100}]}]}),
        ("platform_requests", {"platform": 2, "requests": [{"item": "coal", "count": 9}],
                               "construction_requests": True, "why": "w"}),
        ("landing_pad_requests", {"unit_number": 8, "requests": [], "why": "w"}),
        ("platform_build", {"platform": "Alpha", "why": "w",
                            "tiles": [{"x1": 5, "y1": 0, "x2": 7, "y2": 2}, {"x": 1, "y": 1}],
                            "entities": [{"name": "wooden-chest", "x": 1, "y": 1,
                                          "direction": "north"}]}),
    ]
    for tool, args in calls:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", r
    assert fake_game.acts == [
        ("rocket_silo", {"unit_number": 5, "auto_launch": False, "launch": True, "load": [
            {"item": "space-platform-starter-pack", "count": 1}]}),
        ("platform_create", {"planet": "nauvis", "name": "Alpha"}),
        ("platform_schedule", {"platform": "Alpha", "paused": False, "go_to": 1, "records": [
            {"station": "vulcanus", "unload": False, "wait": [
                {"type": "time", "seconds": 5, "compare": "or"},
                {"type": "item_count", "item": "coal", "count": 3, "comparator": ">="},
                {"type": "damage_taken", "damage": 100}]}]}),
        ("platform_requests", {"platform": 2, "requests": [{"item": "coal", "count": 9}],
                               "construction_requests": True}),
        ("landing_pad_requests", {"unit_number": 8, "requests": []}),
        ("platform_build", {"platform": "Alpha",
                            "entities": [{"name": "wooden-chest", "x": 1, "y": 1,
                                          "direction": "north"}],
                            "tiles": [{"x1": 5, "y1": 0, "x2": 7, "y2": 2}, {"x": 1, "y": 1}]}),
    ]


async def test_reads_restore_empty_lists(tools, fake_game):
    fake_game.space_replies = {
        "rocket_silos": {"silos": {}, "count": 0},
        "landing_pad": {"pads": [{"unit_number": 3, "items": {}, "requests": {}}], "count": 1},
        "platforms": {"platforms": [{"index": 1, "name": "A", "state": "paused",
                                     "schedule": {"records": {}},
                                     "hub": {"items": {}, "requests": {}}}],
                      "count": 1, "locations": {}},
    }
    r = await tools.call("rocket_silos")
    assert r["status"] == "ok" and r["silos"] == []
    r = await tools.call("landing_pad")
    assert r["pads"][0]["requests"] == [] and r["pads"][0]["items"] == {}
    r_remote_pad = await tools.call("landing_pad", {"surface": "vulcanus"})
    assert r_remote_pad["status"] == "ok"
    assert fake_game.space_calls["landing_pad"][-1] == {"surface": "vulcanus"}
    r_remote_silo = await tools.call("rocket_silos", {"surface": "vulcanus"})
    assert r_remote_silo["status"] == "ok"
    assert fake_game.space_calls["rocket_silos"][-1] == {"surface": "vulcanus"}
    r = await tools.call("platforms", {"name": "A", "limit": 3})
    assert r["locations"] == [] and r["platforms"][0]["schedule"]["records"] == []
    assert r["platforms"][0]["hub"]["requests"] == []
    assert fake_game.space_calls["platforms"] == [{"name": "A", "limit": 3}]


def test_arg_helpers_reject_unknown_keys():
    with pytest.raises(ValueError):
        space_args.records([{"station": "nauvis", "x": 1}])
    with pytest.raises(ValueError):
        space_args.wait_condition("w", {"type": "full", "seconds": 1})
    assert space_args.platform_ref("Alpha") == "Alpha" and space_args.platform_ref(3) == 3


# ------------------------------------------------------------------ space_travel

@pytest.mark.parametrize("args", [
    {"why": "w"},                                        # neither
    {"silo": 5, "drop": True, "why": "w"},               # both
    {"silo": 0, "why": "w"},
    {"silo": "5", "why": "w"},
    {"drop": "yes", "why": "w"},
    {"drop": False, "why": "w"},                         # drop false and no silo: nothing
    {"drop": True, "platform": "A", "why": "w"},          # platform only with silo
    {"silo": 5, "platform": 0, "why": "w"},
])
async def test_space_travel_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("space_travel", args)
    assert r.get("status") == "error", r
    assert len(fake_game.received) == received


async def test_space_travel_rides_up_and_drops(tools, fake_game):
    assert "space_travel" in ACTION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed["space_travel"].input_schema["properties"]) == {"silo", "platform", "drop",
                                                                      "why"}
    help_ = await tools.call("tool_help", {"name": "space_travel"})
    assert help_["tier"] == "other" and "in_hub" in help_["description"]
    fake_game.set_outcome("ride_rocket", "finished", None, ticks=2000)
    fake_game.set_outcome("drop_to_planet", "finished", None, ticks=1200)
    r = await tools.call("space_travel", {"silo": 5, "platform": "Alpha", "why": "w"})
    assert r["status"] == "finished", r
    r = await tools.call("space_travel", {"silo": 6, "why": "w"})
    assert r["status"] == "finished", r
    r = await tools.call("space_travel", {"drop": True, "why": "w"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-3:] == [("ride_rocket", {"unit_number": 5, "platform": "Alpha"}),
                                   ("ride_rocket", {"unit_number": 6}),
                                   ("drop_to_planet", {})]


async def test_remote_surface_and_robots_forwarding(tools, fake_game):
    for tool, args in [
        ("rocket_silo", {"unit_number": 5, "auto_launch": True, "surface": "vulcanus", "why": "w"}),
        ("landing_pad_requests", {"unit_number": 6, "requests": [{"item": "coal", "count": 5}],
                                  "surface": "vulcanus", "why": "w"}),
        ("set_train_stop", {"unit_number": 7, "name": "Iron", "surface": "vulcanus", "why": "w"}),
        ("set_schedule", {"unit_number": 8, "records": [{"station": "Iron"}],
                          "surface": "vulcanus", "why": "w"}),
        ("wire", {"from": 1, "to": 2, "color": "red", "surface": "vulcanus", "why": "w"}),
        ("set_circuit", {"unit_number": 3, "read_contents": True, "surface": "vulcanus", "why": "w"}),
        ("set_combinator", {"unit_number": 4, "enabled": True, "surface": "vulcanus", "why": "w"}),
        ("insert_modules", {"unit_number": 9, "module": "speed-module", "robots": True,
                            "surface": "vulcanus", "why": "w"}),
        ("insert_modules", {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "module": "speed-module",
                            "robots": True, "surface": "vulcanus", "why": "w"}),
        ("build_plan", {"entities": [{"name": "wooden-chest", "x": 1, "y": 1}],
                        "as_ghosts": True, "surface": "vulcanus", "why": "w"}),
    ]:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", (tool, r)
        assert fake_game.acts[-1][1].get("surface") == "vulcanus", (tool, fake_game.acts[-1])

    for tool, bad_args in [
        ("insert_modules", {"unit_number": 9, "module": "speed-module",
                            "surface": "vulcanus", "why": "w"}),
        ("insert_modules", {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "module": "speed-module",
                            "robots": True, "replace": True, "why": "w"}),
        ("build_plan", {"entities": [{"name": "wooden-chest", "x": 1, "y": 1}],
                        "surface": "vulcanus", "why": "w"}),
    ]:
        r = await tools.call(tool, bad_args)
        assert r["reason"] == "bad_args", (tool, r)
