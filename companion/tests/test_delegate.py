"""Planner and executor (delegate.py): the split config, the `delegate` tool, the executor's
restricted session, its report, the call budget, yield and continue, take back, the launched
players and the timeline's `agent` mark. Fake claude and fake game; no real player runs."""
import asyncio
import json
import os
import sys

import pytest

from autopilot import launcher
from autopilot.config import Settings
from autopilot.daemon import Daemon
from autopilot.delegate import EXECUTOR_TOOLS, Delegation
from autopilot.runs import Run
from autopilot.tools import build_server
from test_fake_claude_judges import kinds, step_until

OBJ = "Walk to the nearest tree and chop it down"
DONE = "OBJECTIVE COMPLETE"
DELEGATE = {"call": "delegate", "args": {"task": "walk to the tree", "done_when": "you stand there",
                                         "max_calls": 10}}


@pytest.fixture
def split(dsettings):
    dsettings.executor_model_id = "claude-haiku-5-5"
    dsettings.executor_player = "claude"
    dsettings.delegate_grace_s = 1.0
    return dsettings


def planner_results(fake_claude):
    """The results list of the planner's session (the executor's is its own record)."""
    return next(r["results"] for r in fake_claude.records()
                if "results" in r and r.get("agent") is None)


def delegate_result(fake_claude):
    return planner_results(fake_claude)[0]


async def play(daemon, fake_game, dsettings, until=None):
    fake_game.press_take_over(OBJ)
    await step_until(daemon, until or (lambda: fake_game.state == "idle"))
    return Run.open(dsettings.runs_dir, "run-1")


# ------------------------------------------------------------------ settings


def test_same_model_is_no_split(settings):
    assert settings.executor_settings() is None and not settings.split
    settings.executor_model_id = settings.claude_model  # the planner's own model: still none
    settings.executor_player = "claude"
    assert settings.executor_settings() is None
    settings.executor_model_id, settings.executor_player = None, None
    settings.executor_effort = "low"
    assert settings.split and settings.executor_settings().effort == "low"


def test_env_settings():
    s = Settings.from_env({"AUTOPILOT_PLANNER": "claude-fable-5-2", "AUTOPILOT_PLANNER_EFFORT": "high",
                           "AUTOPILOT_EXECUTOR": "local:qwen:30b",
                           "AUTOPILOT_EXECUTOR_EFFORT": "low"})
    assert s.claude_model == "claude-fable-5-2" and s.effort == "high"
    assert (s.executor_player, s.executor_model_id, s.executor_effort) == ("local", "qwen:30b", "low")
    ex = s.executor_settings()
    assert ex.player == "local" and ex.player_model_id == "qwen:30b" and ex.effort == "low"
    plain = Settings.from_env({})
    assert plain.executor_settings() is None


def test_window_choice_sets_the_executor(settings):
    settings.model_choices = ({"id": "claude-sonnet-5-5", "label": "S", "player": "claude"},
                              {"id": "claude-haiku-5-5", "label": "H", "player": "claude"})
    s, why = settings.for_choice({"model": "claude-sonnet-5-5", "effort": "default",
                                  "executor_model": "claude-haiku-5-5", "executor_effort": "low"})
    assert why is None and s.executor_settings().claude_model == "claude-haiku-5-5"
    assert s.executor_settings().effort == "low"
    same, _ = s.for_choice({"executor_model": "same", "executor_effort": "same"})
    assert same.executor_settings() is None
    none, why = settings.for_choice({"executor_model": "nope"})
    assert none is None and "executor model" in why
    cur = s.current_choice()
    assert cur["executor"] == "claude-haiku-5-5" and cur["executor_effort"] == "low"
    assert settings.current_choice()["executor"] == "same"


# ------------------------------------------------------------------ tool lists and prompt


async def names(server):
    return {t.name for t in await server.list_tools()}


async def test_same_model_has_no_delegate_tool_and_the_prompt_is_unchanged(tools):
    listed = {t.name for t in await tools.list_tools()}
    assert "delegate" not in listed and "notes_write" in listed
    assert "delegate" not in launcher.render_system_prompt("x")
    assert launcher.render_system_prompt("x") == launcher.render_system_prompt("x", split=False)


async def test_split_lists_delegate_for_the_planner_only(game, run, split):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    planner = {t.name for t in await build_server(game, run, split, delegation=d).list_tools()}
    executor = {t.name for t in await build_server(game, run, split, role="executor",
                                                   delegation=d).list_tools()}
    assert "delegate" in planner and "notes_write" in planner
    assert "delegate" not in executor
    assert executor <= set(EXECUTOR_TOOLS) and {"do", "walk_to", "place", "wait"} <= executor
    for banned in ("notes_write", "goal", "decide", "set_research", "lesson", "script_save",
                   "script_run", "plan_save", "shoot", "attack_base", "rocket_silo",
                   "platform_create", "wiki"):
        assert banned not in executor, banned
    text = launcher.render_system_prompt("x", split=True)
    assert "`delegate`" in text and "Design, research, notes and goals stay with you" in text
    assert launcher.render_system_prompt("x") in text


async def test_delegate_arguments_are_checked(game, run, split):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    server = build_server(game, run, split, delegation=d)
    for args in ({"task": "", "done_when": "x"}, {"task": "x" * 1501, "done_when": "x"},
                 {"task": "x", "done_when": ""}, {"task": "x", "done_when": "y", "max_calls": 201},
                 {"task": "x", "done_when": "y", "max_calls": 0}):
        r = await server.dispatch("delegate", args)
        assert r["status"] == "error" and r["reason"] == "bad_args", args


def test_a_death_stops_the_executor(game, run):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    d.after_call("walk_to", {"status": "error", "reason": "died", "detail": "x"})
    assert d.halt_reason == "died" and d._halt.is_set()


def test_the_same_failure_in_a_row_is_counted_once(game, run):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    bad = {"status": "error", "reason": "bad_args", "detail": "no belt there"}
    for _ in range(3):
        d.after_call("belt_line", dict(bad))
    d.after_call("map", {"status": "error", "reason": "bad_args", "detail": "other"})
    assert d.failures == [{"tool": "belt_line", "reason": "bad_args", "detail": "no belt there",
                           "times": 3},
                          {"tool": "map", "reason": "bad_args", "detail": "other"}]


# ------------------------------------------------------------------ a delegation end to end


async def test_report_built_events_and_the_agent_mark(daemon, fake_game, fake_claude, split):
    fake_claude.set(steps=[DELEGATE], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"},
                                    {"call": "walk_to", "args": {"x": 6, "y": 2, "why": "reach"}}],
                             result="DONE walked there. " + "x" * 5000)
    run = await play(daemon, fake_game, split)
    r = delegate_result(fake_claude)
    assert r["status"] == "done" and r["calls"] == 2
    assert r["report"].startswith("DONE walked there.") and len(r["report"]) < 2100
    assert r["report"].endswith("(trimmed)")
    assert r["built"] == [] and r["failures"] == []
    calls = kinds(run, "tool_call")
    by_agent = [(c["tool"], c.get("agent")) for c in calls]
    assert ("observe_self", "executor") in by_agent and ("walk_to", "executor") in by_agent
    assert ("delegate", None) in by_agent  # the planner's own call is not marked
    end = kinds(run, "delegation")[-1]
    assert end["stage"] == "end" and end["status"] == "done" and end["calls"] == 2
    assert end["model"] == "claude-haiku-5-5" and end["usage"]["turns"] >= 2
    assert end["usage"]["output_tokens"] > 0


async def test_the_executor_launch_and_tools(daemon, fake_game, fake_claude, split):
    split.executor_effort = "low"
    fake_claude.set(steps=[DELEGATE], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}], result="DONE")
    run = await play(daemon, fake_game, split)
    assert len(fake_claude.launches()) == 1 and len(fake_claude.launches("executor")) == 1
    ex = fake_claude.launches("executor")[0]["argv"]
    arg = lambda flag, a=ex: a[a.index(flag) + 1]  # noqa: E731
    assert arg("--model") == "claude-haiku-5-5" and arg("--effort") == "low"
    prompt = open(arg("--system-prompt-file")).read()
    assert "Do exactly the task" in prompt and "{pacing}" not in prompt
    first = arg("-p")
    assert first.startswith("Task: walk to the tree") and "Done when: you stand there" in first
    assert "Call budget: 25" in first
    assert arg("--mcp-config") != fake_claude.launches()[0]["argv"][
        fake_claude.launches()[0]["argv"].index("--mcp-config") + 1]
    planner_model = fake_claude.launches()[0]["argv"]
    assert planner_model[planner_model.index("--model") + 1] == "claude-sonnet-5-5"
    tool_lists = {r["agent"]: set(r["tools"]) for r in fake_claude.records() if "tools" in r}
    assert "delegate" in tool_lists[None] and "delegate" not in tool_lists["executor"]
    assert "notes_write" in tool_lists[None] and "notes_write" not in tool_lists["executor"]
    assert tool_lists["executor"] <= set(EXECUTOR_TOOLS)
    assert (run.dir / "transcript-executor.jsonl").exists()
    init = [e for e in kinds(run, "delegation") if e["stage"] == "init"]
    assert init and init[0]["ok"] is True
    # the planner's session is the run's session: the executor's init is not a claude_init
    assert len(kinds(run, "claude_init")) == 1


async def test_same_model_run_has_no_executor(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"call": "observe_self"}], result=DONE)
    run = await play(daemon, fake_game, dsettings)
    assert not fake_claude.launches("executor") and not kinds(run, "delegation")
    prompt_path = run.dir / "system-prompt.md"
    assert "delegate" not in prompt_path.read_text()
    tools = [r for r in fake_claude.records() if "tools" in r][0]["tools"]
    assert "delegate" not in tools
    assert run.setup["executor"] is None


async def test_max_calls_is_enforced(daemon, fake_game, fake_claude, split):
    split.delegate_min_calls = 1
    args = dict(DELEGATE["args"], max_calls=2)
    fake_claude.set(steps=[{"call": "delegate", "args": args}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}] * 5, result="BLOCKED enough")
    run = await play(daemon, fake_game, split)
    r = delegate_result(fake_claude)
    assert r["status"] == "budget" and r["calls"] == 2
    ex_calls = [c for c in kinds(run, "tool_call") if c.get("agent") == "executor"]
    assert len(ex_calls) == 5  # three were refused, not run
    assert [c["result"].get("reason") for c in ex_calls[2:]] == ["delegation_budget"] * 3


async def test_a_stuck_executor_is_killed_after_the_grace(daemon, fake_game, fake_claude, split):
    split.delegate_min_calls = 1
    args = dict(DELEGATE["args"], max_calls=1)
    fake_claude.set(steps=[{"call": "delegate", "args": args}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"sleep": 60}])
    split.delegate_grace_s = 0.3
    await play(daemon, fake_game, split)
    r = delegate_result(fake_claude)
    assert r["status"] == "budget" and r["calls"] == 1
    pid = fake_claude.launches("executor")[0]["pid"]
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_yield_and_continue(daemon, fake_game, fake_claude, split):
    split.delegate_yield_s = 0.4
    fake_claude.set(steps=[DELEGATE,
                           {"call": "place", "args": {"item": "stone-furnace", "x": 1, "y": 1,
                                                    "why": "meanwhile"}}]
                    + [{"call": "continue_command", "args": {"why": "wait for the executor"}}] * 12,
                    result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"sleep": 2.0}], result="DONE late")
    await play(daemon, fake_game, split)
    results = planner_results(fake_claude)
    assert results[0]["status"] == "yielded" and results[0]["calls"] <= 1
    assert "continue_command" in results[0]["next"]
    assert results[1]["status"] == "error" and results[1]["reason"] == "delegation_running"
    final = [x for x in results[2:] if x.get("status") == "done"]
    assert final and final[0]["report"] == "DONE late"
    assert results[-1] == {"status": "ok", "running": False, "detail": results[-1]["detail"]}
    assert "nothing is running" in results[-1]["detail"]  # the delegation is over: plainly said


async def test_take_back_kills_the_executor(daemon, fake_game, fake_claude, split):
    fake_claude.set(steps=[DELEGATE, {"sleep": 60}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"sleep": 60}])
    fake_game.press_take_over(OBJ)
    await step_until(daemon, lambda: any(r.get("tools") and r.get("agent") == "executor"
                                         for r in fake_claude.records()))
    await asyncio.sleep(0.3)
    ex_pid = fake_claude.launches("executor")[0]["pid"]
    fake_game.press_take_back()
    await daemon.step()
    await step_until(daemon, lambda: fake_game.state == "idle")
    assert daemon.active is None
    await asyncio.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(ex_pid, 0)
    run = Run.open(split.runs_dir, "run-1")
    assert [e["reason"] for e in kinds(run, "run_end")][-1] == "take_back"
    end = [e for e in kinds(run, "delegation") if e["stage"] == "end"][-1]
    assert end["status"] == "blocked" and end["halt"] == "stopped"


# ------------------------------------------------------------------ the players launched


@pytest.mark.parametrize("player,model,env_key", [
    ("codex", "gpt-6.2-sol", "AUTOPILOT_CODEX_MODEL"),
    ("agy", "gemini-4-hydrogen-high", "AUTOPILOT_AGY_MODEL"),
    ("local", "my-local", "AUTOPILOT_LOCAL_MODEL")])
async def test_other_players_launch_as_executor(daemon, fake_game, fake_claude, split, monkeypatch,
                                               player, model, env_key):
    seen = []

    def command(s):
        seen.append(s.player)
        return list(split.claude_bin)

    monkeypatch.setattr(launcher, "claude_command", command)
    split.executor_player, split.executor_model_id = player, model
    fake_claude.set(steps=[DELEGATE], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}], result="DONE")
    await play(daemon, fake_game, split)
    assert "claude" in seen and player in seen
    ex = fake_claude.launches("executor")[0]
    assert ex["env"][env_key] == model
    assert fake_claude.launches()[0]["env"][env_key] is None  # the planner is still Claude


# ------------------------------------------------------------------ usage


async def test_executor_usage_is_its_own_rows_in_the_run_usage(daemon, fake_game, fake_claude,
                                                              split):
    import json as _json
    fake_claude.set(steps=[DELEGATE], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}, {"call": "observe_self"}],
                             result="DONE")
    run = await play(daemon, fake_game, split)
    data = _json.loads((run.dir / "usage.json").read_text())["sessions"]
    ex = [v for v in data.values() if v.get("agent") == "executor"]
    planner = [v for v in data.values() if v.get("agent") is None]
    assert len(ex) == 1 and len(planner) == 1
    assert ex[0]["messages"] >= 2 and ex[0]["output"] > 0
    assert planner[0]["messages"] >= 1
    from autopilot import usage as usage_mod
    tr = usage_mod.UsageTracker(run.dir / "usage.json")
    assert tr.executor_totals()["out"] == ex[0]["output"]
    assert tr.window_payload()["executor"]["out"] == ex[0]["output"]
    assert tr.run_totals()["out"] == ex[0]["output"] + planner[0]["output"]
    assert "[exec]" in usage_mod.report(run.dir)


async def test_a_low_budget_is_raised_to_the_minimum(daemon, fake_game, fake_claude, split):
    args = dict(DELEGATE["args"], max_calls=3)
    fake_claude.set(steps=[{"call": "delegate", "args": args}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}] * 5, result="DONE all")
    await play(daemon, fake_game, split)
    r = delegate_result(fake_claude)
    assert r["status"] == "done" and r["calls"] == 5
    assert r["max_calls"] == 25 and r["max_calls_asked"] == 3


async def test_a_reports_lesson_lines_are_kept_for_later_sessions(daemon, fake_game, fake_claude,
                                                                  split):
    fake_claude.set(steps=[DELEGATE], result=DONE)
    fake_claude.set_executor(steps=[{"call": "observe_self"}],
                             result="DONE built it\nLesson: inserters drop on the far lane")
    run = await play(daemon, fake_game, split)
    lines = [json.loads(x) for x in run.adjustments_path.read_text().splitlines()]
    assert [e["text"] for e in lines] == ["inserters drop on the far lane"]
    assert lines[0]["evidence"]["tool"] == "executor report"
    assert lines[0]["evidence"]["result_quote"] == "DONE built it"

