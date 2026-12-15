"""`ride` and walk_to's `car` option: the argument checks and the pass-through to the mod's
commands (the driving itself is tests_lua/test_ride.py and tests_ingame/test_ingame_ride.py)."""
import pytest

from autopilot.delegate import EXECUTOR_TOOLS
from autopilot.tiers import CORE_TOOLS
from autopilot.tools import ACTION_TOOLS


def test_it_is_a_second_tier_executor_action_tool():
    assert "ride" in ACTION_TOOLS and "ride" in EXECUTOR_TOOLS and "ride" not in CORE_TOOLS


async def test_a_car_ride_reaches_the_game(tools, fake_game):
    r = await tools.call("ride", {"x": 10, "y": -5.5, "vehicle": 12, "why": "far drills"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("ride", {"x": 10, "y": -5.5, "vehicle": 12})]


async def test_a_train_ride_reaches_the_game(tools, fake_game):
    r = await tools.call("ride", {"station": "Iron", "why": "to the mine"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("ride", {"station": "Iron"})]


@pytest.mark.parametrize("args", [
    {}, {"x": 1}, {"station": ""}, {"station": 3}, {"station": "A", "x": 1, "y": 2},
    {"x": 1, "y": 2, "vehicle": 0}, {"x": 1, "y": 2, "vehicle": 1.5},
])
async def test_bad_args_are_refused_before_the_game(tools, fake_game, args):
    r = await tools.call("ride", {**args, "why": "go"})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_walk_to_passes_car_false_and_refuses_a_non_boolean(tools, fake_game):
    r = await tools.call("walk_to", {"x": 1, "y": 2, "car": False, "why": "walk"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("walk_to", {"x": 1, "y": 2, "car": False})]
    r = await tools.call("walk_to", {"x": 1, "y": 2, "car": "no", "why": "walk"})
    assert r["reason"] == "bad_args"


async def test_walk_to_passes_through_enemies_and_refuses_a_non_boolean(tools, fake_game):
    r = await tools.call("walk_to", {"x": 1, "y": 2, "through_enemies": True, "why": "armed"})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("walk_to", {"x": 1, "y": 2, "through_enemies": True})]
    r = await tools.call("walk_to", {"x": 1, "y": 2, "through_enemies": 1, "why": "walk"})
    assert r["reason"] == "bad_args"


async def test_walk_to_without_car_sends_no_car_argument(tools, fake_game):
    await tools.call("walk_to", {"x": 1, "y": 2, "why": "walk"})
    assert fake_game.acts == [("walk_to", {"x": 1, "y": 2})]


# ------------------------------------------------------------------ pave

PAVE = {"item": "stone-brick", "x1": 0, "y1": 5, "x2": 40, "y2": 5, "why": "a path to the bus"}


def test_pave_is_a_second_tier_executor_action_tool():
    assert "pave" in ACTION_TOOLS and "pave" in EXECUTOR_TOOLS and "pave" not in CORE_TOOLS


async def test_pave_reaches_the_game(tools, fake_game):
    r = await tools.call("pave", PAVE)
    assert r["status"] == "finished", r
    assert fake_game.acts == [("pave", {"item": "stone-brick", "x1": 0, "y1": 5, "x2": 40,
                                        "y2": 5})]


@pytest.mark.parametrize("patch", [{"item": "Stone Brick"}, {"item": 3}, {"x2": 70},
                                   {"y1": -60}, {"x1": "a"}])
async def test_pave_bad_args_are_refused_before_the_game(tools, fake_game, patch):
    r = await tools.call("pave", {**PAVE, **patch})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []
