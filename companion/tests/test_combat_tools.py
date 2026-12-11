"""shoot / attack_base / use_item / grid_insert / grid_remove / enemies: the schemas and groups, the
argument checks (a bad call never reaches the game), the args that go to the game, and the enemies
read (empty lists and maps as the mod's JSON writes them) over FakeGame."""
import pytest

from autopilot.tools import ACTION_TOOLS, OBSERVATION_TOOLS

ACTIONS = ("shoot", "attack_base", "use_item", "grid_insert", "grid_remove")


async def test_schemas_and_groups(tools):
    assert all(t in ACTION_TOOLS for t in ACTIONS) and "enemies" in OBSERVATION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    for t in ACTIONS:
        assert "why" in listed[t].input_schema["properties"], t
    assert "why" not in listed["enemies"].input_schema["properties"]
    assert set(listed["attack_base"].input_schema["required"]) == {"x", "y", "why"}
    assert set(listed["grid_insert"].input_schema["properties"]) == {"equipment", "x", "y", "why"}
    assert set(listed["shoot"].input_schema["properties"]) == {
        "unit_number", "x", "y", "duration_s", "why"}


@pytest.mark.parametrize("tool,args", [
    ("shoot", {"unit_number": 5}),                                  # no why
    ("shoot", {"why": "w"}),                                        # no target
    ("shoot", {"x": 1, "why": "w"}),
    ("shoot", {"unit_number": 0, "why": "w"}),
    ("shoot", {"unit_number": 5, "duration_s": 0, "why": "w"}),
    ("shoot", {"unit_number": 5, "duration_s": 500, "why": "w"}),
    ("attack_base", {"x": 1, "why": "w"}),
    ("attack_base", {"x": 1, "y": 2, "retreat_health": 1.5, "why": "w"}),
    ("attack_base", {"x": "a", "y": 2, "why": "w"}),
    ("use_item", {"why": "w"}),
    ("use_item", {"item": "Raw Fish", "why": "w"}),
    ("use_item", {"item": "grenade", "x": 3, "why": "w"}),
    ("grid_insert", {"why": "w"}),
    ("grid_insert", {"equipment": "battery-equipment", "x": 1, "why": "w"}),
    ("grid_insert", {"equipment": "battery-equipment", "x": -1, "y": 0, "why": "w"}),
    ("grid_insert", {"equipment": "battery-equipment", "x": 0.5, "y": 0, "why": "w"}),
    ("grid_remove", {"equipment": "BAD", "why": "w"}),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args):
    received = len(fake_game.received)
    r = await tools.call(tool, args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_args_go_to_the_game(tools, fake_game):
    for k in ACTIONS:
        fake_game.set_outcome(k, "finished", None, ticks=0)
    calls = [
        ("shoot", {"unit_number": 7, "duration_s": 4, "why": "w"}),
        ("shoot", {"x": 3.5, "y": -2, "why": "w"}),
        ("attack_base", {"x": 50, "y": 10, "retreat_health": 0.5, "why": "w"}),
        ("attack_base", {"x": 50, "y": 10, "why": "w"}),
        ("use_item", {"item": "raw-fish", "why": "w"}),
        ("use_item", {"item": "grenade", "x": 3, "y": 4, "why": "w"}),
        ("grid_insert", {"equipment": "solar-panel-equipment", "x": 0, "y": 2, "why": "w"}),
        ("grid_insert", {"equipment": "battery-equipment", "why": "w"}),
        ("grid_remove", {"equipment": "battery-equipment", "why": "w"}),
    ]
    for tool, args in calls:
        r = await tools.call(tool, args)
        assert r["status"] == "finished", r
    assert fake_game.acts == [
        ("shoot", {"unit_number": 7, "duration_s": 4}),
        ("shoot", {"x": 3.5, "y": -2}),
        ("attack_base", {"x": 50, "y": 10, "retreat_health": 0.5}),
        ("attack_base", {"x": 50, "y": 10}),
        ("use_item", {"item": "raw-fish"}),
        ("use_item", {"item": "grenade", "x": 3, "y": 4}),
        ("grid_insert", {"equipment": "solar-panel-equipment", "x": 0, "y": 2}),
        ("grid_insert", {"equipment": "battery-equipment"}),
        ("grid_remove", {"equipment": "battery-equipment"}),
    ]


async def test_blocked_reports_pass_through(tools, fake_game):
    fake_game.set_outcome("attack_base", "blocked", "retreated", 300,
                          {"cleared": False, "retreat_reason": "health",
                           "kills": {"units": 2, "worms": 1, "spawners": 0}})
    r = await tools.call("attack_base", {"x": 1, "y": 2, "why": "w"})
    assert r["status"] == "blocked" and r["reason"] == "retreated"
    assert r["report"]["retreat_reason"] == "health" and r["report"]["kills"]["worms"] == 1


async def test_enemies_reads_with_empty_lists_restored(tools, fake_game):
    fake_game.enemies_reply = {
        "units": {}, "spawners": [{"unit_number": 9, "name": "biter-spawner", "kind": "spawner",
                                   "position": {"x": 50, "y": 0}, "health": 350}],
        "worms": {}, "others": {}, "units_total": 0, "spawners_total": 1, "worms_total": 0,
        "evolution": {"factor": 0.1, "unit_tier": "small"},
        "bases": [{"place": {"x": 50, "y": 0}, "spawners": 1, "worms": 0, "worm_names": {},
                   "threat": {"score": 1.4, "level": "low"}}]}
    r = await tools.call("enemies", {"x": 40, "y": 0, "radius": 30})
    assert r["status"] == "ok", r
    assert r["units"] == [] and r["worms"] == [] and r["others"] == []
    assert r["spawners"][0]["unit_number"] == 9 and r["bases"][0]["worm_names"] == {}
    assert fake_game.enemies_calls == [{"x": 40, "y": 0, "radius": 30}]


@pytest.mark.parametrize("args", [{"x": 1}, {"radius": 0}, {"radius": 1000}, {"x": "a", "y": 1}])
async def test_enemies_bad_args(tools, args):
    r = await tools.call("enemies", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"
