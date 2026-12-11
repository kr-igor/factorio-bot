"""rebuild_list / rebuild_plan: the destroyed buildings not yet back, and their plan."""
from autopilot.rebuild import RebuildLog, classify
from test_planning_plans import world_game  # noqa: F401  (the fixture)


def lost(name, x, y, tick=100, **extra):
    return {"event": "destroyed", "name": name, "position": {"x": x, "y": y}, "tick": tick,
            "cause": "small-biter", **extra}


async def feed(tools, fake_game, *events):
    tools.server.game.observation_events = True
    fake_game.game_events.extend(events)
    await tools.call("observe_self")  # the events arrive with a result


def test_log_keeps_one_record_per_position_the_latest():
    log = RebuildLog()
    log.add([lost("stone-furnace", 5.0, 5.0, tick=1),
             lost("assembling-machine-2", 5.0, 5.0, tick=2, recipe="iron-gear-wheel",
                  direction="east")])
    assert list(log.records.values()) == [{"name": "assembling-machine-2", "x": 5.0, "y": 5.0,
                                           "tick": 2, "recipe": "iron-gear-wheel",
                                           "direction": "east"}]


def test_classify_rebuilt_blocked_missing():
    recs = [{"name": "a", "x": 1.0, "y": 1.0, "tick": 1},
            {"name": "b", "x": 9.0, "y": 9.0, "tick": 1},
            {"name": "c", "x": 20.0, "y": 20.0, "tick": 1}]
    world = [{"name": "a", "x": 1.0, "y": 1.0}, {"name": "wall", "x": 9.0, "y": 9.5}]
    missing, blocked, rebuilt = classify(recs, world)
    assert [r["name"] for r in missing] == ["c"]
    assert blocked[0]["blocked_by"] == "wall" and [r["name"] for r in rebuilt] == ["a"]


async def test_rebuild_list_and_plan_with_recipe(tools, world_game):  # noqa: F811
    await feed(tools, world_game,
               lost("assembling-machine-2", 10.5, 10.5, direction="north",
                    recipe="iron-gear-wheel"),
               lost("stone-furnace", 40, 40), lost("stone-furnace", 45.0, 40.0),
               {"event": "built", "name": "x", "position": {"x": 0, "y": 0}})
    world_game.entities = [{"name": "stone-furnace", "type": "furnace",
                            "position": {"x": 40, "y": 40}}]       # one of them is back
    r = await tools.call("rebuild_list")
    assert r["status"] == "ok" and r["missing"] == 2 and r["already_rebuilt"] == 1, r
    assert any(p.get("recipes") == {"iron-gear-wheel": 1} for p in r["places"])
    only = await tools.call("rebuild_list", {"x1": 0, "y1": 0, "x2": 20, "y2": 20})
    assert only["missing"] == 1
    p = await tools.call("rebuild_plan", {"name": "back"})
    assert p["status"] == "ok" and p["saved"] == "back" and p["planned"] == 2, p
    shown = await tools.call("plan_show", {"name": "back"})
    ents = shown["plan"]["entities"]
    assert {"name": "assembling-machine-2", "x": 10.5, "y": 10.5, "direction": "north",
            "recipe": "iron-gear-wheel"} in ents
    assert len(ents) == 2


async def test_something_else_in_the_spot_is_blocked_not_planned(tools, world_game):  # noqa: F811
    await feed(tools, world_game, lost("stone-furnace", 40, 40))
    world_game.entities = [{"name": "wooden-chest", "type": "container",
                            "position": {"x": 40, "y": 40}}]
    r = await tools.call("rebuild_list")
    assert r["missing"] == 1 and r["blocked"] == 1 and r["places"][0]["blocked"] == 1
    p = await tools.call("rebuild_plan")
    assert p["status"] == "error" and p["reason"] == "nothing_to_rebuild"


async def test_nothing_destroyed(tools, world_game):  # noqa: F811
    r = await tools.call("rebuild_list")
    assert r["missing"] == 0 and r["places"] == [] and "note" in r
