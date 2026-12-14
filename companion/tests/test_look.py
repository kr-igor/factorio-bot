"""`look` (delegate.py, tools.py, daemon.py): the planner's factual question answered by a short
read-only session. Fake claude and fake game; no real player runs."""
import pytest

from autopilot import delegate, launcher
from autopilot.config import Settings
from autopilot.delegate import LOOK_MOVE_TOOLS, LOOK_TOOLS, Delegation
from autopilot.tools import ACTION_TOOLS, build_server, look_result
from test_delegate import DONE, play, planner_results
from test_fake_claude_judges import kinds

LOOK = {"call": "look", "args": {"question": "why is the gear module at 40,10 starved?",
                                 "max_calls": 5}}


@pytest.fixture
def split(dsettings):
    dsettings.executor_model_id = "claude-haiku-5-5"
    dsettings.executor_player = "claude"
    dsettings.delegate_grace_s = 1.0
    return dsettings


async def names(server):
    return {t.name for t in await server.list_tools()}


def test_setting_and_prompt():
    assert Settings.from_env({}).planner_look
    assert not Settings.from_env({"AUTOPILOT_LOOK": "0"}).planner_look
    text = launcher.render_system_prompt("x", split=True, look=True)
    assert "`look`" in text and "the design stays yours" in text
    assert "`look`" not in launcher.render_system_prompt("x", split=True)
    look = launcher.render_look_prompt()
    assert "You only read" in look and "{pacing}" not in look and "Claude" not in look


def test_look_tools_are_reads_only():
    assert not (set(LOOK_TOOLS) - set(LOOK_MOVE_TOOLS)) & set(ACTION_TOOLS)
    assert set(LOOK_MOVE_TOOLS) <= set(LOOK_TOOLS)   # reads beyond 64 tiles need a walk
    for banned in ("do", "notes_write", "plan_save", "script_save", "script_run",
                   "route", "delegate", "look", "set_research"):
        assert banned not in LOOK_TOOLS, banned


async def test_the_planner_has_look_and_the_look_session_only_reads(game, run, split):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    assert "look" in await names(build_server(game, run, split, delegation=d))
    reader = await names(build_server(game, run, split, role="look", delegation=d))
    assert reader <= set(LOOK_TOOLS) and {"area_status", "belt_line", "trace"} <= reader
    assert "look" not in await names(build_server(game, run, split, role="executor",
                                                  delegation=d))
    split.planner_look = False
    assert "look" not in await names(build_server(game, run, split, delegation=d))


async def test_look_arguments_are_checked(game, run, split):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    server = build_server(game, run, split, delegation=d)
    for args in ({"question": ""}, {"question": "x" * 801}, {"question": "x", "max_calls": 31},
                 {"question": "x", "max_calls": 0}):
        r = await server.dispatch("look", args)
        assert r["status"] == "error" and r["reason"] == "bad_args", args


def test_look_result_statuses():
    done = {"status": "done", "calls": 3, "report": "ANSWER the belt is empty", "built": [],
            "failures": []}
    assert look_result(done) == {"status": "answered", "calls": 3,
                                 "answer": "ANSWER the belt is empty"}
    r = look_result({**done, "report": "UNKNOWN checked x", "failures": [{"tool": "map"}]})
    assert r["status"] == "unknown" and r["failures"] == [{"tool": "map"}]
    assert look_result({**done, "status": "budget"})["status"] == "budget"
    assert look_result({**done, "status": "blocked", "report": "(no report)"})["status"] == \
        "unknown"
    y = {"status": "yielded", "calls": 1}
    assert look_result(y) is y


# ------------------------------------------------------------------ end to end


async def test_a_look_end_to_end(daemon, fake_game, fake_claude, split):
    split.specialist_model_id = "claude-sonnet-5-5"
    fake_claude.set(steps=[LOOK], result=DONE)
    fake_claude.set_executor(steps=[{"call": "area_status"}, {"call": "observe_self"}],
                             result="ANSWER no iron plate reaches it. " + "x" * 3000)
    run = await play(daemon, fake_game, split)
    r = planner_results(fake_claude)[0]
    assert r["status"] == "answered" and r["calls"] == 2
    assert r["answer"].startswith("ANSWER no iron plate") and len(r["answer"]) < 1300
    assert set(r) == {"status", "calls", "answer"}
    (lk,) = fake_claude.launches("look")
    argv = lk["argv"]
    arg = lambda flag: argv[argv.index(flag) + 1]  # noqa: E731
    assert arg("--model") == "claude-sonnet-5-5"
    assert "You only read" in open(arg("--system-prompt-file")).read()
    assert arg("-p").startswith("Question: why is the gear module") and "Call budget: 5" in arg("-p")
    tools = {r["agent"]: set(r["tools"]) for r in fake_claude.records() if "tools" in r}
    assert tools["look"] <= set(LOOK_TOOLS)
    by_agent = [(c["tool"], c.get("agent")) for c in kinds(run, "tool_call")]
    assert ("area_status", "look") in by_agent and ("look", None) in by_agent
    end = kinds(run, "delegation")[-1]
    assert end["stage"] == "end" and end["look"] is True and end["model"] == "claude-sonnet-5-5"
    assert (run.dir / "transcript-look.jsonl").exists()
    from autopilot.usage import report
    text = report(run.dir)
    assert "[look] " in text and "\nlook " in text


async def test_a_look_past_its_budget_is_stopped(daemon, fake_game, fake_claude, split):
    fake_claude.set(steps=[{"call": "look", "args": {"question": "what is at 0,0?",
                                                     "max_calls": 2}}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"call": "scan"}, {"call": "map"}],
                             result="BUDGET read two things")
    await play(daemon, fake_game, split)
    r = planner_results(fake_claude)[0]
    assert r["status"] == "budget" and r["calls"] == 2, r


async def test_an_action_never_reaches_the_game_from_a_look(game, run, split, fake_game):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    server = build_server(game, run, split, role="look", delegation=d)
    sent = len(fake_game.received)
    for name, args in (("place", {"why": "w"}), ("mine", {"why": "w"})):   # moving is allowed
        with pytest.raises(Exception, match="Unknown tool"):
            await server.call_tool(name, args)
    assert len(fake_game.received) == sent


def test_report_trim_by_kind():
    assert delegate.trim_report("x" * 3000, delegate.LOOK_REPORT_CHARS).endswith("(trimmed)")
    assert len(delegate.trim_report("x" * 3000, delegate.LOOK_REPORT_CHARS)) < 1300


async def test_a_yielded_look_answers_through_continue_command(daemon, fake_game, fake_claude,
                                                               split):
    split.delegate_yield_s = 0.4
    fake_claude.set(steps=[LOOK] + [{"call": "continue_command", "args": {"why": "w"}}] * 12,
                    result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"sleep": 2.0}],
                             result="ANSWER late")
    await play(daemon, fake_game, split)
    results = planner_results(fake_claude)
    assert results[0]["status"] == "yielded" and "the look" in results[0]["next"]
    final = [x for x in results[1:] if x.get("status") == "answered"]
    assert final and final[0] == {"status": "answered", "calls": 1, "answer": "ANSWER late"}
