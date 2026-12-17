import asyncio
import json
import logging
import time
from pathlib import Path

import pytest

from autopilot import launcher
from autopilot.daemon import Daemon, ResumeError, work_dir
from autopilot.runs import Run

async def step_until(daemon, cond, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await daemon.step()
        await asyncio.sleep(0.02)


def run_dirs(settings):
    return sorted(d for d in settings.runs_dir.iterdir()
                  if not d.name.startswith(".") and d.name != "lineages")


def ends(run):
    return [e for e in run.timeline_entries() if e["kind"] == "run_end"]


def sent(fake_game, prefix):
    return [line for line in fake_game.received if line.startswith(prefix)]


async def test_takeover_starts_run_and_claude(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop a tree")
    await daemon.step()
    # the default run option: the game keeps running between commands
    assert fake_game.state == "running" and not fake_game.paused
    assert fake_game.pause_options == [False] and dsettings.pause_while_thinking is False
    await step_until(daemon, lambda: fake_claude.launches())
    assert fake_claude.started_with_objective("chop a tree")
    launch = fake_claude.launches()[0]
    assert launch["env"]["CLAUDE_CONFIG_DIR"] == str(dsettings.claude_config_dir)
    assert launch["env"]["MCP_TOOL_TIMEOUT"] == "600000"
    assert launch["env"]["ANTHROPIC_API_KEY"] is None
    assert launch["env"]["CLAUDE_CODE_SESSION_ID"] is None
    assert launch["cwd_entries"] == []  # Claude starts in an empty dir
    run = Run.open(dsettings.runs_dir, "run-1")
    assert Path(launch["cwd"]).resolve() == work_dir(dsettings, run).resolve()
    argv = launch["argv"]
    mcp_path = Path(argv[argv.index("--mcp-config") + 1])
    prompt_path = Path(argv[argv.index("--system-prompt-file") + 1])
    assert mcp_path.parent == run.dir and prompt_path.parent == run.dir
    assert "chop a tree" in prompt_path.read_text()
    assert launcher.PACING_RUNNING in prompt_path.read_text()
    setup = json.loads((run.dir / "setup.json").read_text())
    assert setup["seed"] == fake_game.seed and setup["model"] == "claude-sonnet-5-5"
    assert setup["pause_while_thinking"] is False
    assert setup["claude_code_version"] == "9.9.9" and len(setup["prompt_tools_sha256"]) == 64
    # a fresh map took the companion's lineage proposal; the store is the lineage's
    assert setup["lineage_id"] == fake_game.lineage_id and len(setup["lineage_id"]) == 32
    assert run.plans_dir == dsettings.runs_dir / "lineages" / setup["lineage_id"] / "plans"
    await step_until(daemon, lambda: any(e["kind"] == "claude_init"
                                         for e in run.timeline_entries()))
    init = next(e for e in run.timeline_entries() if e["kind"] == "claude_init")
    assert init["model"] == "fake-model" and init["session_id"] == "sess-1"
    assert "mcp__factorio__walk_to" in init["tools"]


async def test_claude_finished_ends_run(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"call": "observe_self"},
                           {"call": "walk_to", "args": {"x": 6, "y": 2, "why": "reach tree"}}],
                    result="Chopped. OBJECTIVE COMPLETE")
    fake_game.press_take_over("chop a tree")
    await step_until(daemon, lambda: fake_game.state == "idle")
    assert daemon.active is None and not fake_game.paused
    assert any('"reason":"claude_finished"' in line for line in sent(fake_game, "/ap_end"))
    run = Run.open(dsettings.runs_dir, "run-1")
    calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
    assert [c["tool"] for c in calls] == ["observe_self", "walk_to"]
    assert calls[1]["why"] == "reach tree"
    end = ends(run)[-1]
    assert end["reason"] == "claude_finished" and end["objective_complete"] is True
    assert end["gave_up"] is False and end["session_id"] == "sess-1"
    assert end["last_result"] == "Chopped. OBJECTIVE COMPLETE"
    assert (run.dir / "transcript.jsonl").read_text().count("\n") >= 3
    assert fake_claude.results()[0]["results"][1]["status"] == "finished"


async def test_take_back_while_tool_call_blocked(daemon, fake_game, fake_claude, dsettings):
    """The player takes back while Claude's walk_to is blocked waiting on the game; the daemon
    must kill Claude and end the run without waiting for that tool call."""
    fake_game.set_walk_outcome("running", None, ticks=None)
    fake_claude.set(steps=[{"call": "walk_to", "args": {"x": 500, "y": 0, "why": "far"}},
                           {"sleep": 60}])
    fake_game.press_take_over("walk far")
    await step_until(daemon, lambda: fake_game.acts)
    await asyncio.sleep(0.2)  # the tool call is now polling ap_status
    claude = daemon.active.claude
    # The mod's take back, as seen before it has interrupted the command: still running.
    fake_game.state = "take_back"
    fake_game.paused = False
    t0 = time.monotonic()
    await daemon.step()
    assert time.monotonic() - t0 < 6
    assert not claude.running and daemon.active is None
    assert fake_game.state == "idle"
    assert any('"reason":"take_back"' in line for line in sent(fake_game, "/ap_end"))
    run = Run.open(dsettings.runs_dir, "run-1")
    assert ends(run)[-1]["reason"] == "take_back"
    assert ends(run)[-1]["session_id"] == "sess-1"


async def test_take_back_via_mod_interrupts_tool_and_ends(daemon, fake_game, fake_claude,
                                                          dsettings):
    fake_game.set_walk_outcome("running", None, ticks=None)
    fake_claude.set(steps=[{"call": "walk_to", "args": {"x": 500, "y": 0, "why": "far"}},
                           {"sleep": 60}])
    fake_game.press_take_over("walk far")
    await step_until(daemon, lambda: fake_game.acts)
    fake_game.press_take_back()
    await step_until(daemon, lambda: daemon.active is None)
    run = Run.open(dsettings.runs_dir, "run-1")
    assert fake_game.state == "idle" and ends(run)[-1]["reason"] == "take_back"


async def test_pause_while_thinking_setting_is_sent_and_told(fake_game, fake_claude,
                                                             dsettings):
    dsettings.pause_while_thinking = True
    fake_claude.set(steps=[{"sleep": 30}])
    d = Daemon(dsettings)
    try:
        fake_game.press_take_over("chop a tree")
        await d.step()
        assert fake_game.state == "running" and fake_game.paused
        assert fake_game.pause_options == [True]
        await step_until(d, lambda: fake_claude.launches())
        run = Run.open(dsettings.runs_dir, "run-1")
        assert json.loads((run.dir / "setup.json").read_text())["pause_while_thinking"] is True
        argv = fake_claude.launches()[0]["argv"]
        prompt = Path(argv[argv.index("--system-prompt-file") + 1]).read_text()
        assert launcher.PACING_PAUSED in prompt and launcher.PACING_RUNNING not in prompt
    finally:
        await d.shutdown()


async def test_claude_crash_suspends_and_keeps_the_run(daemon, fake_game, fake_claude,
                                                       dsettings, caplog):
    caplog.set_level(logging.WARNING)
    fake_claude.set(steps=[{"call": "observe_self"}], exit_code=3, result="usage limit")
    fake_game.press_take_over("chop a tree")
    await step_until(daemon, lambda: daemon.active and daemon.active.suspended)
    # the mod's run stays; the game runs on (no pause_while_thinking), the character idle
    assert fake_game.state == "running" and not fake_game.paused
    assert sent(fake_game, "/ap_end") == []
    run = Run.open(dsettings.runs_dir, "run-1")
    end = ends(run)[-1]
    assert end["reason"] == "suspended" and end["session_id"] == "sess-1"
    assert end["exit_code"] == 3
    assert f"python -m autopilot resume {run.dir_name}" in caplog.text
    # Polling on leaves it alone; Take back ends it.
    for _ in range(3):
        await daemon.step()
    assert fake_game.state == "running"
    fake_game.press_take_back()
    await daemon.step()
    assert fake_game.state == "idle" and ends(run)[-1]["reason"] == "take_back"


async def test_restart_with_live_run_ends_it(fake_game, dsettings):
    Run.create(dsettings.runs_dir, "run-7", "chop", {"seed": 1}, {})
    fake_game.press_take_over("chop", run_id="run-7")
    fake_game.state, fake_game.paused = "running", True
    d = Daemon(dsettings)
    try:
        await d.step()
    finally:
        await d.shutdown()
    assert fake_game.state == "idle" and not fake_game.paused
    assert any('"reason":"companion_restarted"' in line for line in sent(fake_game, "/ap_end"))
    assert ends(Run.open(dsettings.runs_dir, "run-7"))[-1]["reason"] == "companion_restarted"


async def test_startup_in_take_back_ends_it(fake_game, dsettings):
    fake_game.press_take_over("chop", run_id="run-8")
    fake_game.state = "take_back"
    d = Daemon(dsettings)
    try:
        await d.step()
    finally:
        await d.shutdown()
    assert fake_game.state == "idle"
    assert any('"reason":"take_back"' in line for line in sent(fake_game, "/ap_end"))


async def test_startup_with_pending_request_starts_it(daemon, fake_game, fake_claude):
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop a tree")  # pressed while the companion was down
    await daemon.step()
    assert fake_game.state == "running" and daemon.active is not None


async def test_rcon_outage_logged_once_and_polling_continues(daemon, fake_game, caplog):
    caplog.set_level(logging.INFO, logger="autopilot.daemon")
    await daemon.step()
    await fake_game.stop()
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1.2:  # many polls across at least one reconnect attempt
        await daemon.step()
        await asyncio.sleep(0.02)
    down = [r for r in caplog.records if "game unreachable" in r.getMessage()]
    assert len(down) == 1
    await fake_game.start()
    fake_game.press_take_over("x")
    fake_game.state = "idle"
    await step_until(daemon, lambda: any("reachable again" in r.getMessage()
                                         for r in caplog.records))
    assert len([r for r in caplog.records if "game unreachable" in r.getMessage()]) == 1


async def test_resume_reuses_session_and_run_dir(fake_game, fake_claude, dsettings):
    fake_claude.set(session_id="sess-42", steps=[{"call": "notes_write", "args": {"text": "plan"}}],
                    exit_code=1, result="crashed")
    first = Daemon(dsettings)
    try:
        fake_game.press_take_over("chop a tree")
        await step_until(first, lambda: first.active and first.active.suspended)
    finally:
        await first.shutdown()  # Ctrl-C: a suspended run is left for resume
    assert fake_game.state == "running" and not fake_game.paused
    run = Run.open(dsettings.runs_dir, "run-1")
    n_entries = len(run.timeline_entries())
    transcript_lines = (run.dir / "transcript.jsonl").read_text().count("\n")

    fake_claude.set(session_id="ignored", steps=[{"call": "notes_read"}],
                    result="OBJECTIVE COMPLETE")
    second = Daemon(dsettings, resume="run-1")
    try:
        await step_until(second, lambda: fake_game.state == "idle")
    finally:
        await second.shutdown()
    launch = fake_claude.launches()[-1]
    assert launch["argv"][launch["argv"].index("--resume") + 1] == "sess-42"
    assert Path(launch["cwd"]).resolve() == work_dir(dsettings, run).resolve()
    assert run_dirs(dsettings) == [run.dir]
    entries = run.timeline_entries()
    assert len(entries) > n_entries
    kinds = [e["kind"] for e in entries[n_entries:]]
    assert kinds[0] == "run_resume" and entries[n_entries]["session_id"] == "sess-42"
    assert "tool_call" in kinds and kinds[-1] == "run_end"
    assert entries[-1]["reason"] == "claude_finished" and entries[-1]["session_id"] == "sess-42"
    # the resume prompt carried the notebook: a read of it says unchanged
    assert fake_claude.results()[-1]["results"][0]["notes"] == "unchanged since you last saw it"
    resumed = fake_claude.launches()[-1]["argv"]
    assert "## notebook" in resumed[resumed.index("-p") + 1]
    assert "plan" in resumed[resumed.index("-p") + 1]
    assert (run.dir / "transcript.jsonl").read_text().count("\n") > transcript_lines


async def test_resume_refuses_when_game_not_in_that_run(fake_game, fake_claude, dsettings):
    run = Run.create(dsettings.runs_dir, "run-3", "chop", {}, {})
    run.timeline.record("run_end", reason="suspended", session_id="s")
    d = Daemon(dsettings, resume=run.dir_name)
    try:
        with pytest.raises(ResumeError):
            await d.step()
    finally:
        await d.shutdown()


def test_resume_refuses_a_run_that_was_not_suspended(dsettings):
    run = Run.create(dsettings.runs_dir, "run-4", "chop", {}, {})
    run.timeline.record("run_end", reason="take_back", session_id="s")
    with pytest.raises(ResumeError):
        Daemon(dsettings, resume="run-4")


async def test_shutdown_with_live_claude_ends_run(fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 60}])
    d = Daemon(dsettings)
    fake_game.press_take_over("chop")
    await step_until(d, lambda: fake_claude.launches())
    claude = d.active.claude
    await d.shutdown()
    assert not claude.running and fake_game.state == "idle"
    assert ends(Run.open(dsettings.runs_dir, "run-1"))[-1]["reason"] == "companion_stopped"


async def test_run_forever_cancel_shuts_down(fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 60}])
    d = Daemon(dsettings)
    fake_game.press_take_over("chop")
    task = asyncio.create_task(d.run_forever())
    deadline = time.monotonic() + 10
    while not fake_claude.launches():
        assert time.monotonic() < deadline
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake_game.state == "idle"


async def test_launch_failure_ends_run(daemon, fake_game, dsettings, tmp_path):
    dsettings.claude_bin = str(tmp_path / "no-such-claude")
    fake_game.press_take_over("chop")
    await daemon.step()
    assert fake_game.state == "idle" and daemon.active is None
    run = Run.open(dsettings.runs_dir, "run-1")
    assert ends(run)[-1]["reason"] == "launch_failed"
    assert any(e["kind"] == "error" for e in run.timeline_entries())


async def test_run_lost_when_game_forgets_it(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 60}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_claude.launches())
    claude = daemon.active.claude
    fake_game.state, fake_game.run_id = "idle", None  # e.g. an older save was loaded
    await daemon.step()
    assert not claude.running and daemon.active is None
    assert ends(Run.open(dsettings.runs_dir, "run-1"))[-1]["reason"] == "run_lost"


async def test_run_ended_by_the_game_uses_its_reason(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"sleep": 60}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_claude.launches())
    claude = daemon.active.claude
    # The companion missed the take_back (e.g. RCON was down) and the mod ended the run itself.
    fake_game.press_take_back()
    fake_game.take_back_times_out()
    await daemon.step()
    assert not claude.running and daemon.active is None
    assert ends(Run.open(dsettings.runs_dir, "run-1"))[-1]["reason"] == "take_back_no_companion"
    assert sent(fake_game, "/ap_end") == []


async def test_last_ended_of_another_run_is_still_run_lost(daemon, fake_game, fake_claude,
                                                             dsettings):
    fake_claude.set(steps=[{"sleep": 60}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_claude.launches())
    fake_game.state, fake_game.run_id = "idle", None
    fake_game.last_ended = {"run_id": "run-other", "reason": "x", "tick": 1}
    await daemon.step()
    assert ends(Run.open(dsettings.runs_dir, "run-1"))[-1]["reason"] == "run_lost"


async def test_a_game_speed_setting_is_applied_at_the_run_start(daemon, fake_game, fake_claude,
                                                                 dsettings):
    dsettings.game_speed = 3.0
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop a tree")
    await daemon.step()
    await step_until(daemon, lambda: fake_claude.launches())
    assert fake_game.speed == 3.0


def test_game_speed_setting_bounds():
    import pytest
    from autopilot.config import Settings
    assert Settings.from_env({"AUTOPILOT_GAME_SPEED": "2"}).game_speed == 2.0
    assert Settings.from_env({}).game_speed is None
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_GAME_SPEED": "10"})


async def test_the_player_model_reaches_the_game_for_each_player_kind(
        fake_game, fake_claude, dsettings, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_LOCAL_MODEL", "my-local-model")
    monkeypatch.setenv("AUTOPILOT_CODEX_MODEL", "gpt-6.2-sol")
    monkeypatch.setenv("AUTOPILOT_AGY_MODEL", "gemini-4-hydrogen-high")
    # every kind launches the fake: never a real Codex or Antigravity CLI
    monkeypatch.setattr(launcher, "claude_command", lambda s: list(dsettings.claude_bin))
    dsettings.claude_model = "claude-haiku-5-5"
    for kind, model in (("claude", "claude-haiku-5-5"), ("local", "my-local-model"),
                        ("codex", "gpt-6.2-sol"), ("agy", "gemini-4-hydrogen-high")):
        dsettings.player = kind
        fake_game.model = fake_game.model_player = None
        d = Daemon(dsettings)
        try:
            fake_claude.set(steps=[{"sleep": 30}])
            fake_game.press_take_over("x")
            await step_until(d, lambda: fake_game.state == "running")
            assert (fake_game.model, fake_game.model_player) == (model, kind)
        finally:
            await d.shutdown()
        fake_game.state = "idle"


async def test_a_resumed_run_sends_the_model_again(fake_game, fake_claude, dsettings):
    fake_claude.set(session_id="sess-42", steps=[], exit_code=1, result="crashed")
    first = Daemon(dsettings)
    try:
        fake_game.press_take_over("chop a tree")
        await step_until(first, lambda: first.active and first.active.suspended)
    finally:
        await first.shutdown()
    fake_game.model = fake_game.model_player = None
    fake_claude.set(session_id="x", steps=[], result="OBJECTIVE COMPLETE")
    second = Daemon(dsettings, resume="run-1")
    try:
        await step_until(second, lambda: fake_game.state == "idle")
    finally:
        await second.shutdown()
    assert (fake_game.model, fake_game.model_player) == (dsettings.claude_model, "claude")
