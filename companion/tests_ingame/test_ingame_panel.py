"""The Autopilot panel's status lines against the real game (2.1.25), through the companion's own
tools on the test server: `goal` sets the Goal line, an action's `why` goes with its ap_act to
the Now line, the thinking seconds come on the poll. The server has no player, so the lines are
read with devtools' dev_panel (what every player's panel shows). Display only: nothing the player
observes changes."""
import asyncio
import re

from autopilot import judge
from test_ingame_actions import end_any_run, poll, start_run, teleport
from test_ingame_build_plan import companion


def panel(h):
    r = h.rcon("dev_panel", {})
    assert r["ok"] is True, r
    lines = r.get("lines") or {}
    return {k: (lines[k]["caption"] if k in lines else None)
            for k in ("goal", "now", "thinking")}, r


def test_goal_command_and_thinking_on_the_panel(harness, tmp_path):
    h = harness
    end_any_run(h)
    try:
        teleport(h, 0, 0)
        start_run(h)
        settings, client, game, Run, build_server = companion(h, tmp_path)

        async def main():
            await client.connect()
            setup = await game.setup(lineage_id="ingame-panel-0123456789")
            run = Run.create(settings.runs_dir, "ingame-panel", "test", setup, {})
            server = build_server(game, run, settings)
            seen = {}
            seen["start"], start_raw = await asyncio.to_thread(panel, h)
            before = await server.dispatch("observe_self", {})
            r = await server.dispatch("goal", {"text": "Smelt iron for the first labs"})
            assert r == {"status": "ok", "goal": "Smelt iron for the first labs"}, r
            seen["goal"] = (await asyncio.to_thread(panel, h))[0]
            # a command that runs long enough to be seen running
            task = asyncio.create_task(server.dispatch(
                "wait", {"ticks": 120, "why": "Let the furnaces smelt a few plates"}))
            for _ in range(100):
                await asyncio.sleep(0.02)
                p = await game.poll()
                if (p.get("command") or {}).get("status") == "running":
                    break
            seen["running"] = (await asyncio.to_thread(panel, h))[0]
            res = await task
            assert res["status"] == "finished", res
            seen["after"] = (await asyncio.to_thread(panel, h))[0]
            await game.poll(thinking_s=40)
            seen["thinking"], raw = await asyncio.to_thread(panel, h)
            # the progress row: the objective's rate target from the companion's poll
            rate = judge.panel_rate("iron-plate at 2 per second")
            await game.poll(objective_rate=rate)
            _, rated = await asyncio.to_thread(panel, h)
            after = await server.dispatch("observe_self", {})
            notes = await server.dispatch("notes_read", {})
            await client.close()
            return seen, raw, before, after, notes, run, start_raw, rated

        seen, raw, before, after, notes, run, start_raw, rated = asyncio.run(main())
        print("panel", seen, raw)
        # (the goal line keeps a goal set earlier in this game: none, or this test's own)
        assert seen["start"]["goal"] in ("Goal: (none set yet)",
                                         "Goal: Smelt iron for the first labs")
        assert seen["start"]["now"] == "Now: (no command yet)"
        assert seen["start"]["thinking"] == "Thinking…"
        assert seen["goal"]["goal"] == "Goal: Smelt iron for the first labs"
        assert seen["running"] == {"goal": "Goal: Smelt iron for the first labs",
                                   "now": "Now: wait: Let the furnaces smelt a few plates",
                                   "thinking": None}
        assert seen["after"]["now"] == "Last: wait: Let the furnaces smelt a few plates"
        assert seen["after"]["thinking"] == "Thinking…"
        assert seen["thinking"]["thinking"] == "Thinking… 40 s"
        assert raw["lines"]["now"]["tooltip"] == "Last: wait: Let the furnaces smelt a few plates"
        # display only: what the player observes is the same (but the tick the wait spent)
        for k in ("position", "inventory", "health"):
            assert before.get(k) == after.get(k), k
        assert notes["goal"] == "Smelt iron for the first labs"
        assert run.goal_read() == "Smelt iron for the first labs"
        assert poll(h)["paused"] is True
        # the whole window's model (what a player with the default view sees)
        m = start_raw["model"]
        assert m["status"]["key"] == "thinking" and m["status"]["caption"] == "Thinking"
        assert m["action"] == {"caption": "Take back", "enabled": True}
        assert m["minimised"] is False and "progress" not in m  # no rate target yet
        assert m["objective"]["editable"] is False and m["objective"]["expanded"] is False
        assert m["objective"]["line"]["caption"] == "Objective: in-game action test"
        m = raw["model"]
        assert m["status"]["caption"] == "Thinking 40 s"
        assert m["goal"]["caption"] == "Goal: Smelt iron for the first labs"
        assert m["now"]["caption"] == "Last: wait: Let the furnaces smelt a few plates"
        m = rated["model"]
        assert re.fullmatch(r"Iron plate \d+(\.\d)? / 2 per s", m["progress"]["caption"]), m
        assert 0 <= m["progress"]["value"] <= 1
    finally:
        end_any_run(h)
    # no run live: the lines are hidden, the window idle with the objective box
    lines, raw = panel(h)
    assert lines == {"goal": None, "now": None, "thinking": None}
    m = raw["model"]
    assert m["status"]["caption"] == "Idle" and m["action"]["caption"] == "Take over"
    assert m["objective"]["editable"] is True
    assert "goal" not in m and "now" not in m and "progress" not in m


def test_model_line_and_no_claude_in_the_panel_texts(harness):
    """ap_start's model and player show as "Model: <model> (<Player>)" while the run is live and
    "Last model: ..." after it; a start without a model has no line; ap_model sets it again (a
    resumed run); the panel's texts name no model vendor."""
    h = harness
    end_any_run(h)
    try:
        teleport(h, 0, 0)

        def line():
            r = h.rcon("dev_panel", {})
            assert r["ok"] is True, r
            m = r["model"].get("model")
            return m["caption"] if m else None

        r = h.rcon("dev_take_over", {"objective": "in-game model test"})
        assert h.rcon("ap_start", {"run_id": r["run_id"], "model": "gpt-6.2-sol",
                                   "player": "codex"})["ok"] is True
        assert line() == "Model: gpt-6.2-sol (Codex)"
        status = h.rcon("dev_panel", {})["model"]["status"]
        texts = [status["caption"], status["tooltip"]]
        assert h.rcon("ap_model", {"model": "claude-haiku-5-5", "player": "claude"})["ok"] is True
        assert line() == "Model: claude-haiku-5-5 (Claude)"
        assert h.rcon("ap_end", {"run_id": r["run_id"], "reason": "done"})["ok"] is True
        assert line() == "Last model: claude-haiku-5-5 (Claude)"
        idle = h.rcon("dev_panel", {})["model"]["status"]
        texts += [idle["caption"], idle["tooltip"]]
        r = h.rcon("dev_take_over", {"objective": "in-game model test 2"})
        assert h.rcon("ap_start", {"run_id": r["run_id"]})["ok"] is True
        assert line() is None
        live = h.rcon("dev_panel", {})["model"]["status"]
        texts += [live["caption"], live["tooltip"]]
        assert not any("Claude" in t for t in texts), texts
    finally:
        end_any_run(h)


def test_model_dropdowns_from_ap_models_and_the_choice_in_the_poll(harness):
    """ap_models sets the window's Model / Effort options (the window as a default player sees
    it); the choice sent with Take over comes back in ap_poll's `choice`; the drop-downs are
    disabled while the run is live. Display only."""
    h = harness
    end_any_run(h)
    try:
        teleport(h, 0, 0)
        options = [{"id": "claude-sonnet-5-5", "label": "Sonnet 5.5", "player": "claude"},
                   {"id": "gpt-6.2-sol", "label": "Codex Sol", "player": "codex"}]
        r = h.rcon("ap_models", {"options": options,
                                 "current": {"id": "claude-sonnet-5-5", "effort": "high"}})
        assert r["ok"] is True and r["count"] == 2, r
        assert h.rcon("ap_poll", {})["models_set"] is True
        c = h.rcon("dev_panel", {})["model"]["choice"]
        assert c["models"] == ["Sonnet 5.5", "Codex Sol"] and c["model_index"] == 1
        assert c["efforts"] == ["low", "medium", "high", "default"] and c["effort_index"] == 3
        assert c["enabled"] is True
        r = h.rcon("dev_take_over", {"objective": "in-game choice test", "model": "gpt-6.2-sol",
                                     "effort": "low"})
        poll = h.rcon("ap_poll", {})
        assert poll["state"] == "requested"
        assert poll["choice"] == {"model": "gpt-6.2-sol", "effort": "low"}
        assert h.rcon("ap_start", {"run_id": r["run_id"]})["ok"] is True
        c = h.rcon("dev_panel", {})["model"]["choice"]
        assert c["enabled"] is False and c["model_index"] == 2 and c["effort_index"] == 1
        assert h.rcon("ap_models", {"options": []})["ok"] is False
    finally:
        end_any_run(h)


def test_pause_while_thinking_box_round_trip(harness, tmp_path):
    """The "Pause while thinking" box: its default is the companion's setting (ap_models'
    current.pause_while_thinking); the choice sent with Take over comes back in ap_poll's
    `choice`, the companion's Settings.for_choice takes it for the run, and ap_start with it
    runs the game on between commands; the box shows the run's choice, locked, while live."""
    from autopilot.config import Settings
    h = harness
    end_any_run(h)
    try:
        teleport(h, 0, 0)
        options = [{"id": "claude-sonnet-5-5", "label": "Sonnet 5.5", "player": "claude"}]
        current = {"id": "claude-sonnet-5-5", "effort": "high", "pause_while_thinking": True}
        assert h.rcon("ap_models", {"options": options, "current": current})["ok"] is True
        box = h.rcon("dev_panel", {})["model"]["pause"]
        assert box == {"state": True, "enabled": True}
        r = h.rcon("dev_take_over", {"objective": "in-game pause choice test",
                                     "pause_while_thinking": False})
        poll = h.rcon("ap_poll", {})
        assert poll["state"] == "requested"
        assert poll["choice"] == {"pause_while_thinking": False}
        # the companion's env default: on (its dirs in tmp_path; no RCON from these settings)
        settings = Settings(runs_dir=tmp_path / "runs", claude_config_dir=tmp_path / "cc",
                            pause_while_thinking=True)
        rs, why = settings.for_choice(poll["choice"])
        assert why is None and rs.pause_while_thinking is False
        assert h.rcon("dev_panel", {})["model"]["pause"] == {"state": False, "enabled": False}
        st = h.rcon("ap_start", {"run_id": r["run_id"],
                                 "pause_while_thinking": rs.pause_while_thinking})
        assert st["ok"] is True and st["pause_while_thinking"] is False and st["paused"] is False
        assert h.rcon("dev_panel", {})["model"]["pause"] == {"state": False, "enabled": False}
        assert h.rcon("ap_end", {"run_id": r["run_id"], "reason": "done"})["ok"] is True
        # idle again: the companion's default (the server has no player to remember a pick)
        assert h.rcon("dev_panel", {})["model"]["pause"] == {"state": True, "enabled": True}
        r = h.rcon("dev_take_over", {"objective": "in-game pause choice test 2",
                                     "pause_while_thinking": True})
        assert h.rcon("ap_poll", {})["choice"] == {"pause_while_thinking": True}
        st = h.rcon("ap_start", {"run_id": r["run_id"], "pause_while_thinking": True})
        assert st["pause_while_thinking"] is True and st["paused"] is True
        assert h.rcon("dev_panel", {})["model"]["pause"] == {"state": True, "enabled": False}
    finally:
        end_any_run(h)
