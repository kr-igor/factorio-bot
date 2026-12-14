"""Planned handoff to a fresh session (daemon.py, launcher.py, tools.py): the context notice
past settings.handoff_tokens, a HANDOFF reply or the hard limit starting a new session."""
from autopilot import launcher
from autopilot.runs import Run
from test_fake_claude_judges import kinds, step_until

OBJ = "Walk to the nearest tree and chop it down"
LOW, HIGH, HARD = 50_000, 100_000, 135_000   # threshold 80k, hard stop at 120k
DONE = "OBJECTIVE COMPLETE"


def call(context):
    return {"call": "observe_self", "args": {}, "context": context}


def notices(run):
    return [e["result"].get("context_handoff") for e in kinds(run, "tool_call")]


async def play(daemon, fake_game, dsettings):
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: fake_game.state == "idle")
    return Run.open(dsettings.runs_dir, "run-1")


async def test_notice_once_then_repeated_after_15_calls(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[call(LOW), call(HIGH)] + [call(HIGH)] * 16, result=DONE)
    run = await play(daemon, fake_game, dsettings)
    got = notices(run)
    assert got[0] is None
    assert got[1] == launcher.HANDOFF_NOTICE
    assert all(g is None for g in got[2:16])
    assert got[16] == launcher.HANDOFF_NOTICE and got[17] is None
    assert not kinds(run, "handoff")


async def test_disabled_gives_no_notice_and_no_handoff(daemon, fake_game, fake_claude, dsettings):
    dsettings.handoff_tokens = 0
    dsettings.continues = 0
    fake_claude.set(steps=[call(HARD), call(HARD)], result="HANDOFF")
    run = await play(daemon, fake_game, dsettings)
    assert notices(run) == [None, None]
    assert not kinds(run, "handoff") and len(fake_claude.launches()) == 1


async def test_handoff_reply_starts_a_fresh_session(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[call(HIGH)], results_seq=["Notes saved. HANDOFF", DONE])
    run = await play(daemon, fake_game, dsettings)
    launches = fake_claude.launches()
    assert len(launches) == 2 and "--resume" not in launches[1]["argv"]
    argv = launches[1]["argv"]
    first = argv[argv.index("-p") + 1]  # the state read for it: no orientation calls
    assert first.startswith(launcher.HANDOFF_PROMPT.split(launcher.READ_AND_OBSERVE)[0])
    assert launcher.ORIENTED in first and "## notebook" in first and "## spm" in first
    o = kinds(run, "orientation")
    assert len(o) == 1 and o[0]["ok"] and o[0]["chars"] > 0
    h = kinds(run, "handoff")
    assert len(h) == 1 and h[0]["n"] == 1 and h[0]["reason"] == "reply"
    assert h[0]["context_tokens"] == HIGH + 10 and h[0]["session_id"] == "sess-1"
    assert not kinds(run, "continue")


async def test_hard_limit_stops_and_restarts(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps_seq=[[call(HARD), {"sleep": 30}], [call(LOW)]], result=DONE)
    run = await play(daemon, fake_game, dsettings)
    assert len(fake_claude.launches()) == 2
    assert "--resume" not in fake_claude.launches()[1]["argv"]
    h = kinds(run, "handoff")
    assert len(h) == 1 and h[0]["reason"] == "hard" and h[0]["context_tokens"] == HARD + 10


async def test_a_verdict_wins_over_handoff(daemon, fake_game, fake_claude, dsettings):
    dsettings.give_up_reviews = 0
    fake_claude.set(steps=[call(HIGH)], result="HANDOFF. GIVING UP: I am blocked")
    run = await play(daemon, fake_game, dsettings)
    assert not kinds(run, "handoff") and len(fake_claude.launches()) == 1
    assert kinds(run, "run_end")[0]["gave_up"] is True


def test_settings():
    from autopilot.config import Settings
    assert Settings.from_env({}).handoff_tokens == 80_000
    assert Settings.from_env({"AUTOPILOT_HANDOFF_TOKENS": "0"}).handoff_tokens == 0


async def test_the_planners_tools_load_on_demand(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[call(LOW)], result=DONE)
    await play(daemon, fake_game, dsettings)
    rec = fake_claude.launches()[0]
    argv = rec["argv"]
    assert "ToolSearch" in argv[argv.index("--tools") + 1]
    assert rec["env"]["ENABLE_TOOL_SEARCH"] == "true"


async def test_planner_tool_search_can_be_turned_off(daemon, fake_game, fake_claude, dsettings):
    dsettings.planner_tool_search = False
    fake_claude.set(steps=[call(LOW)], result=DONE)
    await play(daemon, fake_game, dsettings)
    rec = fake_claude.launches()[0]
    assert rec["argv"][rec["argv"].index("--tools") + 1] == ""
    assert rec["env"]["ENABLE_TOOL_SEARCH"] is None


def test_executor_context_is_its_own_setting():
    from autopilot.config import Settings
    assert Settings.from_env({}).executor_context_tokens == 60_000
    assert Settings.from_env({"AUTOPILOT_EXECUTOR_CONTEXT": "50000"}).executor_context_tokens \
        == 50_000
    assert Settings.from_env({"AUTOPILOT_PLANNER_TOOL_SEARCH": "0"}).planner_tool_search is False
