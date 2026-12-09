"""The Autopilot panel's status lines, companion side: the `goal` tool (sent to the mod, kept per
game lineage, on the timeline, in notes_read), each action's `why` sent with ap_act (display
only), and the thinking seconds on the daemon's poll (at most one per 5 s)."""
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
