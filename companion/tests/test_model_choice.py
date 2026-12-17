"""The game window's Model / Effort choice (config.Settings.for_choice, daemon._start_run): the
choice sent with Take over launches the run, for this run only; it holds across handoffs and
resumes; an unknown model is refused in the window; no choice: the env defaults."""
import sys
from pathlib import Path

import pytest

from autopilot import launcher
from autopilot.config import Settings, default_choices
from autopilot.daemon import Daemon
from autopilot.runs import Run
from test_fake_claude_judges import kinds, step_until

OBJ = "Walk to the nearest tree and chop it down"
HIGH = 100_000   # past the 80k handoff threshold, under the 120k hard stop
DONE = "OBJECTIVE COMPLETE"


@pytest.fixture(autouse=True)
def no_real_players(dsettings, monkeypatch):
    """Codex and local choices must never start the real players: every kind launches the fake."""
    monkeypatch.setattr(launcher, "claude_command", lambda s: list(dsettings.claude_bin))
    monkeypatch.setenv("AUTOPILOT_LOCAL_MODEL", "my-local")
    monkeypatch.setenv("AUTOPILOT_CODEX_MODEL", "gpt-6.2-sol")
    dsettings.model_choices = (
        {"id": "claude-sonnet-5-5", "label": "Sonnet 5.5", "player": "claude"},
        {"id": "claude-haiku-5-5", "label": "Haiku 5.5", "player": "claude"},
        {"id": "gpt-6.2-sol", "label": "Codex Sol", "player": "codex"},
        {"id": "my-local", "label": "Local model", "player": "local"})


def argv_of(launch, flag):
    a = launch["argv"]
    return a[a.index(flag) + 1] if flag in a else None


async def play(daemon, fake_game, dsettings, choice):
    fake_game.press_take_over(OBJ, choice=choice)
    await step_until(daemon, lambda: fake_game.state == "idle")
    return Run.open(dsettings.runs_dir, "run-1")


async def test_a_choice_launches_with_that_model_and_effort(daemon, fake_game, fake_claude,
                                                            dsettings):
    dsettings.effort = "high"
    fake_claude.set(steps=[], result=DONE)
    run = await play(daemon, fake_game, dsettings,
                     {"model": "claude-haiku-5-5", "effort": "low"})
    launch = fake_claude.launches()[0]
    assert argv_of(launch, "--model") == "claude-haiku-5-5"
    assert argv_of(launch, "--effort") == "low"
    assert fake_game.model == "claude-haiku-5-5" and fake_game.model_player == "claude"
    start = run.timeline_entries()[0]
    assert start["kind"] == "run_start"
    assert (start["setup"]["model"], start["setup"]["effort"], start["setup"]["player"]) == \
        ("claude-haiku-5-5", "low", "claude")
    assert dsettings.claude_model == "claude-sonnet-5-5" and dsettings.effort == "high"  # run only


async def test_default_effort_keeps_the_companions(daemon, fake_game, fake_claude, dsettings):
    dsettings.effort = "medium"
    fake_claude.set(steps=[], result=DONE)
    await play(daemon, fake_game, dsettings, {"model": "claude-haiku-5-5", "effort": "default"})
    assert argv_of(fake_claude.launches()[0], "--effort") == "medium"


async def test_no_choice_uses_the_env_defaults(daemon, fake_game, fake_claude, dsettings):
    dsettings.effort = "medium"
    fake_claude.set(steps=[], result=DONE)
    run = await play(daemon, fake_game, dsettings, None)
    launch = fake_claude.launches()[0]
    assert argv_of(launch, "--model") == dsettings.claude_model
    assert argv_of(launch, "--effort") == "medium"
    assert run.setup["player"] == "claude" and run.setup["effort"] == "medium"


async def test_codex_and_local_choices_switch_the_player_kind(fake_game, fake_claude, dsettings):
    for model, kind in (("gpt-6.2-sol", "codex"), ("my-local", "local")):
        d = Daemon(dsettings)
        fake_game.model = fake_game.model_player = None
        try:
            fake_claude.set(steps=[{"sleep": 30}])
            fake_game.press_take_over("x", choice={"model": model, "effort": "high"})
            await step_until(d, lambda: fake_game.state == "running")
            assert (fake_game.model, fake_game.model_player) == (model, kind)
            run = Run.open(dsettings.runs_dir, fake_game.run_id)
            assert run.setup["player"] == kind and run.setup["effort"] == "high"
            assert d._run_settings(run).player == kind
        finally:
            await d.shutdown()
        fake_game.state = "idle"
    assert dsettings.player == "claude"


async def test_the_choice_persists_across_a_handoff(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"call": "observe_self", "args": {}, "context": HIGH}],
                    results_seq=["Notes saved. HANDOFF", DONE])
    await play(daemon, fake_game, dsettings, {"model": "claude-haiku-5-5", "effort": "low"})
    launches = fake_claude.launches()
    assert len(launches) == 2
    for launch in launches:
        assert argv_of(launch, "--model") == "claude-haiku-5-5"
        assert argv_of(launch, "--effort") == "low"


async def test_the_choice_persists_across_a_resume(fake_game, fake_claude, dsettings):
    fake_claude.set(session_id="sess-42", steps=[], exit_code=1, result="crashed")
    first = Daemon(dsettings)
    try:
        fake_game.press_take_over(OBJ, choice={"model": "claude-haiku-5-5", "effort": "low"})
        await step_until(first, lambda: first.active and first.active.suspended)
    finally:
        await first.shutdown()
    fake_game.model = fake_game.model_player = None
    fake_claude.set(session_id="x", steps=[], result=DONE)
    second = Daemon(dsettings, resume="run-1")  # the env default is another model
    try:
        await step_until(second, lambda: fake_game.state == "idle")
    finally:
        await second.shutdown()
    launch = fake_claude.launches()[-1]
    assert "--resume" in launch["argv"]
    assert argv_of(launch, "--model") == "claude-haiku-5-5" and argv_of(launch, "--effort") == "low"
    assert fake_game.model == "claude-haiku-5-5"


async def test_an_unknown_model_is_refused_in_the_window(daemon, fake_game, fake_claude,
                                                         dsettings):
    fake_game.press_take_over(OBJ, choice={"model": "claude-nonexistent", "effort": "low"})
    await step_until(daemon, lambda: fake_game.state == "idle")
    assert not fake_claude.launches()
    assert fake_game.last_ended["reason"] == "model_refused"
    assert "Unknown model" in fake_game.models_calls[-1]["notice"]
    assert not dsettings.runs_dir.exists()  # no run directory was made


async def test_an_unknown_effort_is_refused(daemon, fake_game, fake_claude, dsettings):
    fake_game.press_take_over(OBJ, choice={"model": "claude-haiku-5-5", "effort": "extreme"})
    await step_until(daemon, lambda: fake_game.state == "idle")
    assert not fake_claude.launches() and "effort" in fake_game.models_calls[-1]["notice"]


async def test_models_are_sent_until_the_game_has_them(daemon, fake_game, dsettings):
    await step_until(daemon, lambda: fake_game.models is not None)
    opts = fake_game.models["options"]
    assert [o["id"] for o in opts][:2] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert fake_game.models["current"] == {"id": "claude-sonnet-5-5", "effort": "default",
                                           "executor": "same", "executor_effort": "same",
                                           "pause_while_thinking": False}
    n = len(fake_game.models_calls)
    await daemon.step()
    assert len(fake_game.models_calls) == n  # the game has them: not sent again


async def test_new_companion_refreshes_models_once_even_when_game_had_them(
        fake_game, dsettings):
    fake_game.models = {"options": [{"id": "old", "label": "Old", "player": "claude"}],
                        "current": {"id": "old"}}
    d = Daemon(dsettings)
    try:
        await d.step()
        assert len(fake_game.models_calls) == 1
        assert fake_game.models["options"][0]["id"] == "claude-sonnet-5-5"
        await d.step()
        assert len(fake_game.models_calls) == 1
    finally:
        await d.shutdown()


def test_default_choices_follow_the_machine(monkeypatch):
    monkeypatch.setattr("autopilot.config.shutil.which", lambda b: None)
    ids = [c["id"] for c in default_choices({})]
    assert ids == ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    monkeypatch.setattr("autopilot.config.shutil.which",
                        lambda b: "/bin/codex" if b == "codex" else None)
    out = default_choices({"AUTOPILOT_LOCAL_MODEL": "q"})
    assert [(c["player"], c["id"]) for c in out[4:]] == [
        ("codex", "gpt-6.2-astra"), ("codex", "gpt-6.2-sol"), ("codex", "gpt-6-luna"),
        ("local", "q")]
    out = default_choices({"AUTOPILOT_CODEX_MODEL": "gpt-7-x"})
    assert out[-1] == {"id": "gpt-7-x", "label": "Codex (gpt-7-x)", "player": "codex"}


def test_model_choices_env_and_the_configured_model_is_always_offered():
    s = Settings.from_env({"AUTOPILOT_MODEL_CHOICES": "a=Alpha, codex:gpt-x=Codex X",
                           "AUTOPILOT_CLAUDE_MODEL": "claude-z", "FACTORIO_RCON_PASSWORD": "p"})
    assert [(c["player"], c["id"], c["label"]) for c in s.choices()] == [
        ("claude", "claude-z", "claude-z"), ("claude", "a", "Alpha"), ("codex", "gpt-x", "Codex X")]
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_MODEL_CHOICES": "bogus:x", "FACTORIO_RCON_PASSWORD": "p"})


def prompt_of(launch):
    return Path(argv_of(launch, "--system-prompt-file")).read_text()


def test_the_pause_setting_is_the_windows_default_and_a_choice_overrides_it(dsettings):
    dsettings.pause_while_thinking = True
    assert dsettings.current_choice()["pause_while_thinking"] is True
    s, why = dsettings.for_choice({"pause_while_thinking": False})
    assert why is None and s.pause_while_thinking is False
    assert dsettings.pause_while_thinking is True  # for that run only
    s, _ = dsettings.for_choice({"model": "claude-haiku-5-5"})  # left out: the setting
    assert s.pause_while_thinking is True
    s, why = dsettings.for_choice({"pause_while_thinking": "yes"})
    assert s is None and "Pause while thinking" in why


@pytest.mark.parametrize("env_default,chosen", [(False, True), (True, False)])
async def test_the_windows_pause_choice_plays_the_run_and_holds_across_a_resume(
        fake_game, fake_claude, dsettings, env_default, chosen):
    dsettings.pause_while_thinking = env_default
    fake_claude.set(session_id="sess-7", steps=[], exit_code=1, result="crashed")
    first = Daemon(dsettings)
    try:
        fake_game.press_take_over(OBJ, choice={"pause_while_thinking": chosen})
        await step_until(first, lambda: first.active and first.active.suspended)
    finally:
        await first.shutdown()
    run = Run.open(dsettings.runs_dir, "run-1")
    assert fake_game.pause_options == [chosen] and fake_game.pause_while_thinking is chosen
    assert run.setup["pause_while_thinking"] is chosen
    paced = launcher.PACING_PAUSED if chosen else launcher.PACING_RUNNING
    assert paced in prompt_of(fake_claude.launches()[0])
    fake_claude.set(session_id="x", steps=[], result=DONE)
    second = Daemon(dsettings, resume="run-1")  # the env default says otherwise
    try:
        await step_until(second, lambda: fake_game.state == "idle")
    finally:
        await second.shutdown()
    assert paced in prompt_of(fake_claude.launches()[-1])
    assert second._run_settings(run).pause_while_thinking is chosen


async def test_a_bad_pause_choice_is_refused_in_the_window(daemon, fake_game, fake_claude,
                                                           dsettings):
    fake_game.press_take_over(OBJ, choice={"pause_while_thinking": "sometimes"})
    await step_until(daemon, lambda: fake_game.state == "idle")
    assert not fake_claude.launches()
    assert fake_game.last_ended["reason"] == "model_refused"
    assert "Pause while thinking" in fake_game.models_calls[-1]["notice"]
