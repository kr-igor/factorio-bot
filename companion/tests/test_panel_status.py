"""The Autopilot panel's status lines, companion side: the `goal` tool (sent to the mod, kept per
game lineage, on the timeline, in notes_read), each action's `why` sent with ap_act (display
only), the thinking seconds on the daemon's poll (at most one per 5 s) and the objective's rate
target for the progress row (once per session)."""
import pytest

from autopilot.tools import GOAL_MAX


def _entries(run, kind):
    return [e for e in run.timeline_entries() if e["kind"] == kind]


async def test_goal_is_sent_kept_and_recorded(tools, fake_game, run):
    r = await tools.call("goal", {"text": "  Get red science   running "})
    assert r == {"status": "ok", "goal": "Get red science running"}
    assert fake_game.goal == "Get red science running"
    assert run.goal_read() == "Get red science running"
    assert [e["goal"] for e in _entries(run, "goal")] == ["Get red science running"]
    notes = await tools.call("notes_read")
    assert notes["goal"] == "Get red science running" and notes["notes"] == ""
    assert fake_game.acts == []  # display only: no game action


@pytest.mark.parametrize("args", [{}, {"text": ""}, {"text": "   "}, {"text": 5},
                                  {"text": "x" * (GOAL_MAX + 1)},
                                  {"text": "a goal", "why": "w"}])
async def test_goal_bad_args_change_nothing(tools, fake_game, run, args):
    r = await tools.call("goal", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.goal is None and run.goal_read() is None and _entries(run, "goal") == []


async def test_goal_refused_by_the_game_is_not_recorded(tools, fake_game, run):
    fake_game.fail_next["goal"] = ("no_run", "no run")
    r = await tools.call("goal", {"text": "a goal"})
    assert r["reason"] == "no_run" and run.goal_read() is None


async def test_goal_survives_in_the_lineage(tmp_path):
    from autopilot.runs import Run
    runs = tmp_path / "runs"
    a = Run.create(runs, "run-1", "o", {"lineage_id": "lineage-0001"}, {})
    a.goal_write("Build the smelter column")
    b = Run.create(runs, "run-2", "o", {"lineage_id": "lineage-0001"}, {})
    assert b.goal_read() == "Build the smelter column"
    c = Run.create(runs, "run-3", "o", {"lineage_id": "lineage-0002"}, {})
    assert c.goal_read() is None


async def test_every_action_sends_its_why_for_the_panel(tools, fake_game):
    await tools.call("walk_to", {"x": 3, "y": 4, "why": "Go to the labs to load red packs"})
    assert fake_game.whys == ["Go to the labs to load red packs"]
    assert fake_game.acts == [("walk_to", {"x": 3, "y": 4})]  # not among the action's args
    await tools.call("scan", {"radius": 5})
    await tools.call("insert", {"unit_number": 103, "item": "iron-plate", "count": 1,
                                "why": "x" * 500})
    assert len(fake_game.whys) == 2 and len(fake_game.whys[1]) == 200


async def test_thinking_seconds_at_most_once_per_five_seconds(tools, fake_game):
    server = tools.server
    t = [100.0]
    server._clock = lambda: t[0]
    server.thinking_since = 100.0
    assert server.thinking_report() is None  # under 5 s: nothing yet
    t[0] = 104.9
    assert server.thinking_report() is None
    t[0] = 105.2
    assert server.thinking_report() == 5
    t[0] = 109.0
    assert server.thinking_report() is None  # same 5-s step: not again
    t[0] = 142.0
    assert server.thinking_report() == 40
    # an action: not thinking while it runs; the count starts again when it ends
    await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert server.thinking_since == t[0] and server.thinking_report() is None
    t[0] += 6
    assert server.thinking_report() == 5
    # observations and notes are part of thinking: the count goes on
    await tools.call("scan", {"radius": 5})
    t[0] += 5
    assert server.thinking_report() == 10


async def test_daemon_poll_carries_the_thinking_seconds(game, fake_game):
    await game.poll(thinking_s=40)
    await game.poll()
    assert fake_game.thinking == [40]
    assert fake_game.received[-1].endswith("{}")


def test_daemon_sends_thinking_only_while_claude_plays():
    from types import SimpleNamespace

    from autopilot.daemon import Daemon
    server = SimpleNamespace(thinking_report=lambda: 15)
    claude = SimpleNamespace(done=False)
    a = SimpleNamespace(suspended=False, server=server, claude=claude)
    assert Daemon._thinking(a) == 15
    assert Daemon._thinking(None) is None
    assert Daemon._thinking(SimpleNamespace(suspended=True, server=server, claude=claude)) is None
    assert Daemon._thinking(SimpleNamespace(suspended=False, server=server,
                                            claude=SimpleNamespace(done=True))) is None
    assert Daemon._thinking(SimpleNamespace(suspended=False, server=None, claude=claude)) is None


# --- the progress row: the objective's rate target on the daemon's poll ---------------------

def test_panel_rate_is_the_objective_checks_target():
    from autopilot.judge import panel_rate
    assert panel_rate("Green science at 10 per second") == {
        "item": "logistic-science-pack", "per_s": 10.0, "unit": "s"}
    assert panel_rate("make iron-gear-wheel 30/min") == {
        "item": "iron-gear-wheel", "per_s": 0.5, "unit": "min"}
    assert panel_rate("chop a tree") is None
    assert panel_rate("10 per second of nothing in particular") is None
    assert panel_rate(None) is None


async def _steps(daemon, cond, n=500):
    import asyncio
    for _ in range(n):
        if cond():
            return
        await daemon.step()
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def test_daemon_sends_the_rate_target_once_per_session(daemon, fake_game, fake_claude):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("Red science at 2 per minute")
    await _steps(daemon, lambda: fake_game.objective_rates)
    for _ in range(5):
        await daemon.step()
    assert fake_game.objective_rates == [{"item": "automation-science-pack",
                                          "per_s": 2 / 60, "unit": "min"}]
    assert daemon.active.rate_sent is True


async def test_daemon_sends_no_rate_for_an_objective_without_one(daemon, fake_game, fake_claude):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop a tree")
    await _steps(daemon, lambda: daemon.active is not None and daemon.active.server is not None)
    for _ in range(5):
        await daemon.step()
    assert fake_game.objective_rates == [] and daemon.active.rate_sent is True
    assert not any("objective_rate" in line for line in fake_game.received)


def test_rate_is_sent_once_and_only_with_a_session():
    from types import SimpleNamespace

    from autopilot.daemon import Daemon
    a = SimpleNamespace(suspended=False, server=object(), rate_sent=False,
                        run=SimpleNamespace(objective="iron plates at 5/s"))
    assert Daemon._objective_rate(a) == {"item": "iron-plate", "per_s": 5.0, "unit": "s"}
    a.rate_sent = True
    assert Daemon._objective_rate(a) is None
    assert Daemon._objective_rate(None) is None
    assert Daemon._objective_rate(SimpleNamespace(suspended=False, server=None, rate_sent=False,
                                                  run=a.run)) is None


async def test_poll_carries_the_rate(game, fake_game):
    fake_game.press_take_over("x")
    await game.poll(objective_rate={"item": "iron-plate", "per_s": 1.0, "unit": "s"})
    assert fake_game.objective_rates == [{"item": "iron-plate", "per_s": 1.0, "unit": "s"}]


async def test_actions_remind_of_an_unset_goal_every_tenth_call(tools, fake_game, run):
    from autopilot.tools import GOAL_NUDGE_EVERY
    marks = []
    for _ in range(2 * GOAL_NUDGE_EVERY):
        r = await tools.call("walk_to", {"x": 3, "y": 4, "why": "walk to the iron patch"})
        marks.append("goal_unset" in r)
    assert marks.count(True) == 2 and marks[GOAL_NUDGE_EVERY - 1] and marks[-1]
    assert "goal_unset" not in await tools.call("scan", {"radius": 5})  # observations: never
    await tools.call("goal", {"text": "Smelt iron for the first drills"})
    for _ in range(2 * GOAL_NUDGE_EVERY):
        r = await tools.call("walk_to", {"x": 3, "y": 4, "why": "walk to the iron patch"})
        assert "goal_unset" not in r


async def test_a_goal_left_from_an_earlier_session_is_called_stale(tools, fake_game, run):
    from autopilot.tools import GOAL_NUDGE_EVERY, GOAL_STALE_EVERY
    run.goal_write("Old goal from session 2")
    marks = []
    for _ in range(GOAL_STALE_EVERY + 1):
        r = await tools.call("walk_to", {"x": 3, "y": 4, "why": "walk to the iron patch"})
        marks.append("goal_stale" in r)
        assert "goal_unset" not in r
    assert [i + 1 for i, m in enumerate(marks) if m] == [GOAL_NUDGE_EVERY, GOAL_STALE_EVERY]
    await tools.call("goal", {"text": "New goal"})
    for _ in range(GOAL_STALE_EVERY - 1):
        r = await tools.call("walk_to", {"x": 3, "y": 4, "why": "walk to the iron patch"})
        assert "goal_stale" not in r
