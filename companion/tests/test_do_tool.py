"""`do`: a batch of steps through the single tools' handlers, and the belt_line read's plumbing."""
import asyncio

import pytest

from autopilot.tools import ACTION_TOOLS, DO_TOOLS, OBSERVATION_TOOLS


def calls(run):
    return [e for e in run.timeline_entries() if e["kind"] == "tool_call"]


def step(tool, **args):
    return {"tool": tool, "args": args}


async def test_schema_and_groups(tools):
    assert "do" in ACTION_TOOLS and "belt_line" in OBSERVATION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    assert set(listed["do"].input_schema["required"]) == {"steps", "why"}
    assert "belt_line" in listed
    assert "do" not in DO_TOOLS and "notes_write" not in DO_TOOLS and "goal" not in DO_TOOLS
    assert "continue_command" not in DO_TOOLS and "shoot" not in DO_TOOLS


async def test_steps_run_in_order_with_trimmed_results(tools, fake_game, run):
    fake_game.set_outcome("place", "finished", None, ticks=1)
    r = await tools.call("do", {"why": "set up", "steps": [
        step("walk_to", x=5, y=5),
        step("place", item="stone-furnace", x=6, y=5, direction="east"),
        step("insert", unit_number=103, item="coal", count=2),
        step("set_filters", unit_number=103, items=["coal"])]})
    assert [k for k, _ in fake_game.acts] == ["walk_to", "place", "insert", "set_filters"]
    assert r["status"] == "finished" and r["done"] == 4 and r["of"] == 4
    assert [s["tool"] for s in r["steps"]] == ["walk_to", "place", "insert", "set_filters"]
    place = r["steps"][1]
    assert place["status"] == "finished" and place["unit_number"] > 100
    assert "events" not in str(r["steps"]) and "report" not in place
    assert "stopped_at" not in r and "failed" not in r


async def test_a_step_can_name_the_unit_number_an_earlier_step_built(tools, fake_game):
    r = await tools.call("do", {"why": "w", "steps": [
        step("place", item="wooden-chest", x=6, y=5),
        step("insert", unit_number={"unit_number_of": 1}, item="iron-plate", count=2)]})
    assert r["status"] == "finished"
    unit = r["steps"][0]["unit_number"]
    assert fake_game.acts[1] == ("insert", {"unit_number": unit, "item": "iron-plate", "count": 2})
    for bad in ({"unit_number_of": 2}, {"unit_number_of": 0}, {"unit_number_of": 1, "x": 1}):
        r = await tools.call("do", {"why": "w", "steps": [
            step("walk_to", x=1, y=1), step("insert", unit_number=bad, item="coal")]})
        assert r["status"] == "error" and r["reason"] == "bad_args"
    r = await tools.call("do", {"why": "w", "steps": [
        step("walk_to", x=1, y=1), step("insert", unit_number={"unit_number_of": 1},
                                        item="coal")]})
    assert r["status"] == "error" and "no unit_number" in r["failed"]["detail"]


async def test_each_step_is_its_own_timeline_entry_with_a_batch_id(tools, fake_game, run):
    r = await tools.call("do", {"why": "two", "steps": [step("walk_to", x=1, y=1),
                                                         step("walk_to", x=2, y=2)]})
    entries = calls(run)
    inner = [e for e in entries if e.get("batch")]
    assert [e["tool"] for e in inner] == ["walk_to", "walk_to"]
    assert {e["batch"] for e in inner} == {r["batch"]} and [e["step"] for e in inner] == [1, 2]
    assert inner[0]["why"] == "two" and inner[0]["args"] == {"x": 1, "y": 1}
    assert entries[-1]["tool"] == "do"


async def test_stops_at_the_first_failure(tools, fake_game):
    fake_game.set_outcome("place", "blocked", "cannot_place", ticks=0,
                          report={"detail": "a tree is in the way"})
    r = await tools.call("do", {"why": "w", "steps": [
        step("walk_to", x=1, y=1), step("place", item="stone-furnace", x=30, y=1),
        step("insert", unit_number=103, item="coal", count=1)]})
    assert [k for k, _ in fake_game.acts] == ["walk_to", "place"]
    assert (r["status"], r["reason"]) == ("blocked", "cannot_place")
    assert r["done"] == 1 and r["of"] == 3 and r["stopped_at"] == 2
    assert r["failed"] == {"step": 2, "tool": "place", "status": "blocked",
                           "reason": "cannot_place", "detail": "a tree is in the way"}
    assert len(r["steps"]) == 2


async def test_stop_on_never_runs_them_all(tools, fake_game):
    fake_game.set_outcome("place", "blocked", "no_item", ticks=0)
    r = await tools.call("do", {"why": "w", "stop_on": "never", "steps": [
        step("place", item="x", x=1, y=1), step("walk_to", x=1, y=1),
        step("place", item="y", x=2, y=2)]})
    assert [k for k, _ in fake_game.acts] == ["place", "walk_to", "place"]
    assert r["status"] == "blocked" and r["done"] == 1 and r["failed_steps"] == [1, 3]


async def test_a_bad_step_argument_stops_the_batch_before_the_game(tools, fake_game):
    r = await tools.call("do", {"why": "w", "steps": [
        step("walk_to", x=1, y=1), step("walk_to", x="far", y=1)]})
    assert [k for k, _ in fake_game.acts] == ["walk_to"]
    assert r["status"] == "error" and r["reason"] == "bad_args" and r["stopped_at"] == 2


@pytest.mark.parametrize("steps", [
    [], [step("do", steps=[])], [step("notes_write", text="x")], [step("goal", text="x")],
    [step("continue_command")], [step("wait", ticks=600)], [step("nonsense")],
    [step("scan", since="s1")], [{"tool": "walk_to", "args": {}, "extra": 1}],
    [step("walk_to", x=1, y=1)] * 21, "walk",
])
async def test_disallowed_steps_never_reach_the_game(tools, fake_game, steps):
    received = len(fake_game.received)
    r = await tools.call("do", {"why": "w", "steps": steps})
    assert r["status"] == "error" and r["reason"] == "bad_args"
    assert len(fake_game.received) == received


async def test_a_wait_until_is_allowed(tools, fake_game):
    r = await tools.call("do", {"why": "w", "steps": [
        step("wait", until={"item_count": {"name": "wood", "count": 1}})]})
    assert r["status"] == "finished" and fake_game.acts[0][0] == "wait"


async def test_a_step_needs_no_why_of_its_own_but_may_have_one(tools, fake_game):
    r = await tools.call("do", {"why": "batch why", "steps": [
        step("walk_to", x=1, y=1), {"tool": "walk_to", "args": {"x": 2, "y": 2}, "why": "mine"}]})
    assert r["status"] == "finished"
    assert fake_game.whys[-2:] == ["batch why", "mine"]


async def test_reads_keep_a_small_result(tools, fake_game):
    r = await tools.call("do", {"why": "look", "steps": [step("entity", unit_number=103),
                                                          step("walk_to", x=1, y=1)]})
    assert r["steps"][0]["tool"] == "entity" and r["steps"][0]["status"] == "ok"
    assert r["steps"][0]["unit_number"] == 103


async def test_a_yielded_step_yields_the_batch_and_continue_goes_on(tools, fake_game, settings):
    settings.action_cap_s = 0.2
    fake_game.set_outcome("walk_to", "running", None, ticks=None)
    fake_game.set_outcome("place", "finished", None, ticks=1)
    r = await tools.call("do", {"why": "far", "steps": [
        step("walk_to", x=500, y=0), step("place", item="stone-furnace", x=6, y=5),
        step("walk_to", x=1, y=1)]})
    assert r["status"] == "yielded" and r["stopped_at"] == 1 and r["done"] == 0
    assert "continue_command" in r["next"]
    assert [k for k, _ in fake_game.acts] == ["walk_to"]
    # the walk ends meanwhile; continue_command finishes it and runs the rest
    cmd = fake_game.commands[fake_game.last_command_id] if hasattr(fake_game, "last_command_id") \
        else list(fake_game.commands.values())[-1]
    fake_game.set_outcome("walk_to", "finished", None, ticks=1)
    cmd["status"], cmd["reason"] = "yielded", None
    task = asyncio.create_task(tools.call("continue_command", {"why": "go on"}))
    await asyncio.sleep(0.05)
    cmd["status"] = "finished"
    r2 = await task
    assert r2["status"] == "finished", r2
    assert r2["done"] == 3 and r2["of"] == 3 and r2["batch"] == r["batch"]
    assert [k for k, _ in fake_game.acts] == ["walk_to", "place", "walk_to"]
    assert [s["tool"] for s in r2["steps"]] == ["walk_to", "place", "walk_to"]


async def test_take_back_interrupts_the_batch(tools, fake_game):
    fake_game.set_outcome("place", "interrupted", "take_back", ticks=0)
    r = await tools.call("do", {"why": "w", "stop_on": "never", "steps": [
        step("walk_to", x=1, y=1), step("place", item="x", x=1, y=1),
        step("walk_to", x=2, y=2)]})
    assert [k for k, _ in fake_game.acts] == ["walk_to", "place"]
    assert (r["status"], r["reason"]) == ("interrupted", "take_back") and r["stopped_at"] == 2


async def test_header_notices_appear_once(tools, fake_game):
    fake_game.game_events.append({"tick": 5, "event": "belt_contaminated", "item": "coal"})
    r = await tools.call("do", {"why": "w", "steps": [step("walk_to", x=1, y=1),
                                                       step("walk_to", x=2, y=2)]})
    assert r["game_events"]["events"][0]["event"] == "belt_contaminated"
    assert "game_events" not in str(r["steps"])


async def test_belt_line_args_reach_the_game(tools, fake_game):
    r = await tools.call("belt_line", {"unit_number": 7})
    assert r["status"] == "ok" and fake_game.belt_line_calls == [{"unit_number": 7}]
    await tools.call("belt_line", {"x": 1.5, "y": 2.5, "max_belts": 50})
    assert fake_game.belt_line_calls[-1] == {"x": 1.5, "y": 2.5, "max_belts": 50}
    for bad in ({}, {"x": 1}, {"unit_number": 7, "x": 1, "y": 2},
                {"unit_number": 7, "max_belts": 99999}):
        n = len(fake_game.belt_line_calls)
        r = await tools.call("belt_line", bad)
        assert r["status"] == "error" and len(fake_game.belt_line_calls) == n
    ok = await tools.call("do", {"why": "w", "steps": [step("belt_line", unit_number=7)]})
    assert ok["steps"][0]["tool"] == "belt_line" and ok["status"] == "finished"
