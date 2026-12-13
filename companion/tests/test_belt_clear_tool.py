"""`belt_clear`: argument checks, the pass-through to the mod's command, its place among the
hands-on tools, and the walk to the nearest out-of-reach belt when none is in reach."""
import pytest

from autopilot.delegate import EXECUTOR_TOOLS, HANDS_TOOLS
from autopilot.tiers import CORE_TOOLS
from autopilot.tools import ACTION_TOOLS, AUTO_REACH, DO_ACTIONS


def test_it_is_a_hands_on_action_tool():
    assert "belt_clear" not in CORE_TOOLS  # second tier: tool_help gives its full description
    for group in (ACTION_TOOLS, DO_ACTIONS, AUTO_REACH, EXECUTOR_TOOLS, HANDS_TOOLS):
        assert "belt_clear" in group


async def test_the_call_reaches_the_game(tools, fake_game, run):
    fake_game.set_outcome("belt_clear", "finished", None, ticks=70,
                          report={"removed": {"coal": 20}, "belts_cleared": 10,
                                  "out_of_reach_belts": 0})
    r = await tools.call("belt_clear", {"unit_number": 7, "item": "coal", "max_belts": 80,
                                        "why": "coal on the iron line"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("belt_clear", {"unit_number": 7, "item": "coal",
                                                 "max_belts": 80})
    await tools.call("belt_clear", {"x": 1.5, "y": 2.5, "why": "w"})
    assert fake_game.acts[-1] == ("belt_clear", {"x": 1.5, "y": 2.5})


@pytest.mark.parametrize("args", [
    {}, {"x": 1}, {"unit_number": 7, "x": 1, "y": 2}, {"unit_number": 0},
    {"unit_number": 7, "item": "Coal!"}, {"unit_number": 7, "max_belts": 0},
    {"unit_number": 7, "max_belts": 201},
])
async def test_bad_args_are_refused_before_the_game(tools, fake_game, run, args):
    r = await tools.call("belt_clear", {**args, "why": "w"})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_out_of_reach_walks_beside_the_nearest_belt_and_tries_again(tools, fake_game, run):
    fake_game.set_outcome("belt_clear", "blocked", "out_of_reach", ticks=0,
                          report={"removed": {}, "belts_cleared": 0, "out_of_reach_belts": 4,
                                  "next_belt": {"x": 40.5, "y": 3.5, "unit_number": 9}})
    r = await tools.call("belt_clear", {"unit_number": 7, "why": "w"})
    kinds = [k for k, _ in fake_game.acts]
    assert kinds[-3:] == ["belt_clear", "walk_to", "belt_clear"]
    assert fake_game.acts[-2][1] == {"x": 40.5, "y": 3.5, "tolerance": 3}
    assert r["walked_into_reach"]["to"] == [40.5, 3.5]
