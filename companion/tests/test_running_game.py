"""The game keeps running between commands (the run option pause_while_thinking, off by default):
the option on ap_start, the fake game following it, game events reaching an observation's result,
the thinking seconds, the objective check's window when the game runs on."""
import pytest

from autopilot import judge


async def test_start_sends_the_option_only_when_given(game, fake_game):
    fake_game.press_take_over("x", run_id="r1")
    assert await game.start("r1", pause_while_thinking=False) == {
        "ok": True, "paused": False, "pause_while_thinking": False}
    assert '"pause_while_thinking":false' in fake_game.received[-1]
    assert not fake_game.paused
    await game.end("r1", "x")
    fake_game.press_take_over("x", run_id="r2")
    assert (await game.start("r2"))["paused"] is True  # left out: the mod pauses
    assert "pause_while_thinking" not in fake_game.received[-1]
    assert fake_game.pause_options == [False, None]


async def test_with_the_option_off_nothing_pauses_between_commands(tools, fake_game, settings):
    fake_game.pause_while_thinking, fake_game.paused = False, False
    r = await tools.call("walk_to", {"x": 3, "y": 0, "why": "w"})
    assert r["status"] == "finished" and not fake_game.paused
    fake_game.set_walk_outcome("running", None, None)
    settings.action_cap_s = 0.2
    r = await tools.call("walk_to", {"x": 9, "y": 0, "why": "far"})
    assert r["status"] == "yielded" and not fake_game.paused
    r = await tools.call("cancel", {"why": "stop"})
    assert r["reason"] == "cancelled" and not fake_game.paused


@pytest.fixture
def event_tools(tools):
    """The tools as the daemon builds them: observations ask for the game events too."""
    tools.server.game.observation_events = True
    return tools


async def test_an_attack_while_claude_thinks_reaches_the_next_observation(event_tools,
                                                                          fake_game):
    fake_game.game_events.append({"event": "attacked", "name": "stone-furnace",
                                  "unit_number": 70, "tick": fake_game.tick})
    r = await event_tools.call("observe_self")
    assert r["game_events"]["events"][0]["event"] == "attacked"
    assert '"game_events":true' in fake_game.received[-1]
    assert "game_events" not in await event_tools.call("observe_self")  # once


async def test_the_plain_client_does_not_take_them(tools, fake_game):
    fake_game.game_events.append({"event": "attacked", "name": "stone-furnace", "tick": 1})
    assert "game_events" not in await tools.call("observe_self")
    assert "game_events" not in fake_game.received[-1]
    assert fake_game.game_events  # still there for the next ap_status


async def test_thinking_seconds_count_the_same_while_the_game_runs(tools, fake_game):
    fake_game.pause_while_thinking, fake_game.paused = False, False
    server = tools.server
    t = [100.0]
    server._clock = lambda: t[0]
    await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert not fake_game.paused and server.thinking_since == 100.0
    t[0] = 111.0
    assert server.thinking_report() == 10


async def test_a_window_the_game_overran_is_judged_on_its_own_length():
    """The game runs on between the check's samples and its waits: a window that came out a few
    ticks longer than asked needs that much more, measured over its real length."""
    target = judge.RateTarget(item="iron-gear-wheel", recipe="iron-gear-wheel", per_s=1.0,
                              text="1 gear per second")

    class Game:
        def __init__(self):
            self.tick, self.sum = 0, 0

        async def data(self, args):
            return {"products": [{"name": "iron-gear-wheel", "amount": 1}]}

        async def finished(self, recipe):
            self.tick += 30  # half a second passes between the calls
            self.sum = int(self.tick * 0.96)
            return {"tick": self.tick, "sum": self.sum, "machines": [], "machines_total": 0}

        async def run_command(self, kind, args, cap_s, **kw):
            self.tick += args["ticks"]
            return {"status": "finished"}

    check = await judge.objective_check(Game(), target, window_s=60, tolerance=0.95)
    w = check["windows"][0]
    assert w["ticks"] == 3630 and w["status"] == "passed"
    assert w["needed"] == pytest.approx(60.5 * 0.95, abs=0.01)


async def test_start_sends_the_model_only_when_given(game, fake_game):
    fake_game.press_take_over("x", run_id="r1")
    await game.start("r1", model="gpt-6.2-sol", player="codex")
    sent = fake_game.received[-1]
    assert '"model":"gpt-6.2-sol"' in sent and '"player":"codex"' in sent
    assert (fake_game.model, fake_game.model_player) == ("gpt-6.2-sol", "codex")
    await game.end("r1", "x")
    fake_game.press_take_over("x", run_id="r2")
    await game.start("r2")
    assert "model" not in fake_game.received[-1] and fake_game.model is None
    assert (await game.set_model("m", "local")) == {"ok": True, "model": "m"}
