"""`upgrade`: the argument checks, the pass-through to the mod's command, and the yield / continue /
cancel path every long command shares."""
import asyncio

import pytest

from autopilot.delegate import EXECUTOR_TOOLS
from autopilot.tiers import CORE_TOOLS
from autopilot.tools import ACTION_TOOLS

AREA = {"x1": 0, "y1": 0, "x2": 10, "y2": 10}
GOOD = {**AREA, "from": "inserter", "to": "fast-inserter", "why": "swap the tier"}


def test_it_is_a_core_and_executor_action_tool():
    assert "upgrade" in ACTION_TOOLS and "upgrade" in CORE_TOOLS and "upgrade" in EXECUTOR_TOOLS


async def test_schema_names_from_and_to(tools):
    listed = {t.name: t for t in await tools.list_tools()}
    schema = listed["upgrade"].input_schema
    assert set(schema["required"]) == {"x1", "y1", "x2", "y2", "from", "to", "why"}
    assert "max" in schema["properties"]


async def test_the_call_reaches_the_game(tools, fake_game):
    r = await tools.call("upgrade", {**GOOD, "max": 3})
    assert r["status"] == "finished", r
    assert fake_game.acts == [("upgrade", {**AREA, "from": "inserter", "to": "fast-inserter",
                                           "max": 3})]


@pytest.mark.parametrize("patch", [
    {"x2": 0}, {"y2": -1}, {"x2": 65}, {"y2": 65}, {"from": "Inserter"}, {"to": 3},
    {"max": 0}, {"max": 1.5}, {"x1": "a"},
])
async def test_bad_args_are_refused_before_the_game(tools, fake_game, patch):
    r = await tools.call("upgrade", {**GOOD, **patch})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


async def test_without_why_takes_a_default(tools, fake_game, run):
    args = {k: v for k, v in GOOD.items() if k != "why"}
    await tools.call("upgrade", args)
    e = [e for e in run.timeline_entries() if e["kind"] == "tool_call"][-1]
    assert e["why"] == "upgrade" and e["why_default"] is True


async def test_a_long_job_yields_and_continue_command_finishes_it(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("upgrade", "running", None, ticks=None)
    r = await tools.call("upgrade", GOOD)
    assert r["status"] == "yielded", r
    cmd = list(fake_game.commands.values())[-1]
    task = asyncio.create_task(tools.call("continue_command", {"why": "go on"}))
    await asyncio.sleep(0.05)
    cmd["status"] = "finished"
    r2 = await task
    assert r2["status"] == "finished", r2


async def test_cancel_stops_a_yielded_upgrade(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("upgrade", "running", None, ticks=None)
    r = await tools.call("upgrade", GOOD)
    assert r["status"] == "yielded", r
    c = await tools.call("cancel", {"why": "enough"})
    assert c.get("status") != "error", c
    assert list(fake_game.commands.values())[-1]["status"] in ("interrupted", "cancelled")
