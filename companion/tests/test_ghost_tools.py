"""place_ghost, deconstruct_mark, cancel_mark, cancel_ghosts, network and build_plan as_ghosts
through the tools over FakeGame: what reaches the game, what is refused first, the shapes."""
import pytest


@pytest.fixture
def world_game(fake_game):
    fake_game.tiles_fn = fake_game.world_tiles
    fake_game.entities = []
    fake_game.inventory = {}
    return fake_game


def ghosts(fake_game):
    return [e for e in fake_game.entities if e["type"] == "entity-ghost"]


async def test_place_ghost_reaches_the_game_and_consumes_nothing(tools, fake_game):
    fake_game.inventory.clear()
    r = await tools.call("place_ghost", {"name": "assembling-machine-2", "x": 90, "y": -40,
                                         "direction": "east", "recipe": "iron-gear-wheel",
                                         "why": "far away"})
    assert r["status"] == "finished", r
    assert r["report"]["ghost"]["recipe"] == "iron-gear-wheel"
    assert fake_game.acts[-1] == ("place_ghost", {"name": "assembling-machine-2", "x": 90,
                                                  "y": -40, "direction": "east",
                                                  "recipe": "iron-gear-wheel"})
    assert len(ghosts(fake_game)) == 1 and fake_game.inventory == {}


@pytest.mark.parametrize("tool, args, says", [
    ("place_ghost", {"x": 1, "y": 2}, "name"),
    ("place_ghost", {"name": "Big Thing", "x": 1, "y": 2}, "name"),
    ("place_ghost", {"name": "stone-furnace", "x": "1", "y": 2}, "x"),
    ("place_ghost", {"name": "stone-furnace", "x": 1, "y": 2, "direction": "up"}, "direction"),
    ("place_ghost", {"name": "stone-furnace", "x": 1, "y": 2, "recipe": 5}, "recipe"),
    ("deconstruct_mark", {}, "area"),
    ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 100, "y2": 5}, "64"),
    ("deconstruct_mark", {"x1": 5, "y1": 0, "x2": 1, "y2": 5}, "x2"),
    ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 5, "y2": 5, "kinds": ["cars"]}, "kinds"),
    ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 5}, "y2"),
    ("cancel_mark", {"unit_number": -1}, "unit_number"),
    ("cancel_ghosts", {"x1": 0, "y1": 0, "x2": 5}, "y2"),
])
async def test_bad_args_never_reach_the_game(tools, fake_game, tool, args, says):
    r = await tools.call(tool, {**args, "why": "x"})
    assert r["status"] == "error" and r["reason"] == "bad_args" and says in r["detail"], r
    assert fake_game.acts == []


async def test_mark_selectors_are_passed_through(tools, fake_game):
    await tools.call("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 20, "y2": 20,
                                          "kinds": ["trees"], "why": "clear"})
    await tools.call("deconstruct_mark", {"x": 4.5, "y": 6.5, "why": "one tree"})
    await tools.call("cancel_mark", {"unit_number": 103, "why": "keep it"})
    assert fake_game.acts[-3:] == [
        ("deconstruct_mark", {"x1": 0, "y1": 0, "x2": 20, "y2": 20, "kinds": ["trees"]}),
        ("deconstruct_mark", {"x": 4.5, "y": 6.5}),
        ("cancel_mark", {"unit_number": 103})]


async def test_cancel_ghosts_removes_in_the_area(tools, fake_game):
    for x in (2, 50):
        await tools.call("place_ghost", {"name": "stone-furnace", "x": x, "y": 2, "why": "g"})
    r = await tools.call("cancel_ghosts", {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "why": "undo"})
    assert r["status"] == "finished" and r["report"]["removed"] == 1
    assert len(ghosts(fake_game)) == 1


async def test_build_plan_as_ghosts_inline_needs_no_items(tools, fake_game):
    fake_game.inventory.clear()
    r = await tools.call("build_plan", {
        "entities": [{"name": "stone-furnace", "x": 5, "y": 5},
                     {"name": "assembling-machine-2", "x": 9, "y": 5, "recipe": "iron-gear-wheel"}],
        "as_ghosts": True, "why": "ghosts"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1][1]["as_ghosts"] is True
    assert r["report"]["ghost_count"] == 2 and len(ghosts(fake_game)) == 2
    assert r["report"]["need"] == {"stone-furnace": 1, "assembling-machine-2": 1}


async def test_build_plan_as_ghosts_must_be_boolean(tools, fake_game):
    r = await tools.call("build_plan", {"entities": [{"name": "stone-furnace", "x": 5, "y": 5}],
                                        "as_ghosts": "yes", "why": "x"})
    assert r["status"] == "error" and r["reason"] == "bad_args" and "as_ghosts" in r["detail"]


async def test_build_plan_stored_plan_as_ghosts_in_one_call(tools, fake_game, world_game):
    plan = {"entities": [{"name": "stone-furnace", "x": 2 * i, "y": 2} for i in range(5)]}
    assert (await tools.call("plan_save", {"name": "row", "plan": plan}))["status"] == "ok"
    fake_game.inventory.clear()
    r = await tools.call("build_plan", {"plan_name": "row", "as_ghosts": True, "why": "ghosts"})
    assert r["status"] == "finished", r
    assert r["report"]["plan_name"] == "row" and r["report"]["ghost_count"] == 5
    assert len(ghosts(fake_game)) == 5


async def test_network_passes_the_point_and_returns_the_reply(tools, fake_game):
    fake_game.network_reply = {
        "networks": [{"id": 1, "roboports": 1, "positions": {}, "construction":
                      {"available": 2, "total": 3}, "storage": {"items": 5, "kinds": 1,
                                                                "top": {}}}],
        "pending": {"ghosts": 2, "by_name": {}, "deconstruct": 0, "deconstruct_by_name": {}},
        "blocked": {"examined": 2, "no_coverage": {"count": 2, "sample": {}}}}
    r = await tools.call("network", {"x": 10, "y": 20, "radius": 50})
    assert r["status"] == "ok" and fake_game.network_calls == [{"x": 10, "y": 20, "radius": 50}]
    assert r["networks"][0]["positions"] == [] and r["networks"][0]["storage"]["top"] == []
    assert r["pending"]["by_name"] == [] and r["blocked"]["no_coverage"]["sample"] == []
    r = await tools.call("network", {})
    assert r["status"] == "ok" and fake_game.network_calls[-1] == {}


@pytest.mark.parametrize("args", [{"x": 1}, {"radius": 5}, {"x": 1, "y": 1, "radius": 0},
                                  {"x": 1, "y": 1, "radius": 500}])
async def test_network_bad_args(tools, fake_game, args):
    r = await tools.call("network", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.network_calls == []
