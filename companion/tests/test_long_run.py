"""Long runs: caps, checkpoints, notes per lineage, isolation, resume (longrun.py, daemon.py,
launcher.py), and the 1200-call fake_claude session crossing a cap and a crash."""
import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from autopilot import launcher, longrun
from autopilot.config import CHECKPOINT_TECHS, Settings
from autopilot.daemon import Daemon, ResumeError, resume_point, work_dir
from autopilot.runs import Run
from autopilot.tools import RESULT_LIMIT, _trim, build_server


class ToolCaller:
    """Calls the MCP server's tools in-process (as conftest's, which the full suite's other
    conftest shadows)."""

    def __init__(self, server):
        self.server = server

    async def call(self, name, arguments=None):
        from mcp import Client
        async with Client(self.server) as c:
            return json.loads((await c.call_tool(name, arguments or {})).content[0].text)

LINEAGE_A, LINEAGE_B = "a" * 32, "b" * 32


async def step_until(daemon, cond, timeout=20.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        await daemon.step()
        await asyncio.sleep(0.02)


def kinds(run, kind):
    return [e for e in run.timeline_entries() if e["kind"] == kind]


def chest_plan(n, y=0):
    return {"entities": [{"name": "wooden-chest", "x": i + 0.5, "y": y + 0.5} for i in range(n)]}


# ------------------------------------------------------------------ settings

def test_caps_from_env_off_by_default():
    s = Settings.from_env({})
    assert (s.max_wall_s, s.max_tool_calls, s.max_game_ticks) == (None, None, None)
    assert s.checkpoint_game_min == 30 and s.checkpoint_techs == CHECKPOINT_TECHS
    assert "automation-2" in CHECKPOINT_TECHS and "logistic-science-pack" in CHECKPOINT_TECHS


def test_caps_from_env():
    s = Settings.from_env({"AUTOPILOT_MAX_WALL_S": "14400", "AUTOPILOT_MAX_TOOL_CALLS": "600",
                           "AUTOPILOT_MAX_GAME_TICKS": "0", "AUTOPILOT_CHECKPOINT_GAME_MIN": "10",
                           "AUTOPILOT_CHECKPOINT_TECHS": "automation, logistics,"})
    assert s.max_wall_s == 14400.0 and s.max_tool_calls == 600 and s.max_game_ticks is None
    assert s.checkpoint_game_min == 10 and s.checkpoint_techs == ("automation", "logistics")
    with pytest.raises(ValueError):
        Settings.from_env({"AUTOPILOT_MAX_TOOL_CALLS": "-1"})


# ------------------------------------------------------------------ usage from the timeline

def test_timeline_usage_sums_sessions_and_a_lost_one():
    t0 = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)

    def at(s, kind, **f):
        return {"ts": (t0 + timedelta(seconds=s)).isoformat(), "kind": kind, **f}

    entries = [at(0, "run_start"), at(10, "tool_call", tick_before=100, tick_after=160),
               at(60, "run_end", reason="capped"),
               at(1000, "run_resume"), at(1030, "tool_call", tick_before=160, tick_after=None),
               at(1040, "checkpoint", n=1, ok=True, tick=900),
               at(1100, "tool_call", tick_before=900),  # the companion died here
               at(5000, "run_resume"), at(5020, "tool_call", tick_before=950, tick_after=990)]
    u = longrun.timeline_usage(entries)
    assert u["tool_calls"] == 4
    assert u["wall_s"] == 60 + 100 + 20
    assert u["last_tick"] == 990 and u["checkpoint_n"] == 1 and u["checkpoint_tick"] == 900


def test_save_names_are_the_runs_own(tmp_path):
    run = Run.create(tmp_path, "run-5017-0", "x", {}, {})
    assert longrun.save_name(run, 3) == f"autopilot-{run.dir_name}-3"
    long = Run.create(tmp_path, "r" * 120, "x", {}, {})
    name = longrun.save_name(long, 12)
    assert len(name) <= 100 and name.startswith("autopilot-") and name.endswith("-12")


# ------------------------------------------------------------------ the guard

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def guard_for(tmp_path, caps, *, setup=None, clock=None, minutes=30.0, tick=1000):
    run = Run.create(tmp_path / "runs", "run-1", "x", {"caps": caps, "start_tick": 1000,
                                                       **(setup or {})}, {})
    s = Settings(runs_dir=tmp_path / "runs", claude_config_dir=tmp_path / "cc",
                 checkpoint_game_min=minutes)
    return run, longrun.RunGuard(run, s, tick=tick, clock=clock or Clock())


def test_guard_tool_call_cap(tmp_path):
    _, g = guard_for(tmp_path, {"max_tool_calls": 3})
    for _ in range(3):
        assert g.check() is None
        g.after_call(1000, {"status": "ok"})
    assert g.check() == {"cap": "max_tool_calls", "limit": 3, "used": 3}
    assert g.cap_result()["status"] == "cap_reached"


def test_guard_wall_and_game_tick_caps(tmp_path):
    clock = Clock()
    _, g = guard_for(tmp_path, {"max_wall_s": 100}, clock=clock)
    clock.t = 99
    assert g.check_wall() is None
    clock.t = 100
    assert g.check_wall()["cap"] == "max_wall_s"
    _, g = guard_for(tmp_path / "2", {"max_game_ticks": 3600})
    g.after_call(4599, {})
    assert g.check() is None and g.game_ticks() == 3599
    g.after_call(4600, {})
    assert g.check() == {"cap": "max_game_ticks", "limit": 3600, "used": 3600}


def test_guard_due_checkpoints_notes_and_summaries(tmp_path):
    _, g = guard_for(tmp_path, {}, minutes=1)
    assert g.after_call(1000 + 3599, {}) == []
    assert g.after_call(1000 + 3600, {}) == [("checkpoint", "interval")]
    assert g.after_call(1000 + 3601, {}) == [("checkpoint", "interval")]  # due until saved
    g.last_checkpoint_tick = 4600  # (checkpoint() sets it)
    research = {"game_events": {"events": [
        {"event": "research_finished", "technology": "automation"},
        {"event": "research_finished", "technology": "military"}]}}
    assert g.after_call(4700, research) == [("checkpoint", "research:automation")]
    assert g.after_call(4700, {"game_events": {"events": [
        {"event": "research_finished", "technology": "military"}]}}) == []
    due = []
    for _ in range(95):
        due += g.after_call(4700, {})
    assert g.tool_calls == 100 and ("notes", None) in due and ("summary", None) in due
    assert due.count(("notes", None)) == 2  # calls 50 and 100


async def test_guard_checkpoint_numbers_on_and_records_notes(tmp_path, game, fake_game):
    run, g = guard_for(tmp_path, {})
    run.notes_write("iron at 10,20")
    e1 = await g.checkpoint(game, "interval")
    e2 = await g.checkpoint(game, "run_end")
    assert [e1["n"], e2["n"]] == [1, 2] and e1["ok"] and e1["notes"] == "iron at 10,20"
    assert fake_game.saves == [f"autopilot-{run.dir_name}-1", f"autopilot-{run.dir_name}-2"]
    fake_game.multiplayer = False
    e3 = await g.checkpoint(game, "interval")
    assert e3["ok"] is False and "multiplayer" in e3["error"] and len(fake_game.saves) == 2
    # a new session of the run numbers on from the timeline
    g2 = longrun.RunGuard(run, Settings(runs_dir=tmp_path, claude_config_dir=tmp_path))
    assert g2.checkpoint_n == 2 and g2.tool_calls == 0


def test_guard_counts_tokens_once_per_message(tmp_path):
    _, g = guard_for(tmp_path, {})
    u = {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7}
    g.add_usage("m1", u)
    g.add_usage("m1", u)  # the same message's next content block
    g.add_usage("m2", {**u, "cache_read_input_tokens": 200})
    assert g.usage()["tokens"] == {"output": 14, "context": 205}


# ------------------------------------------------------------------ isolation

REAL_INIT = {  # the shape of Claude Code 2.1.340's init event in a real run (2026-12-08)
    "type": "system", "subtype": "init", "tools": ["mcp__factorio__walk_to"],
    "mcp_servers": [{"name": "factorio", "status": "connected", "source": "dynamic"}],
    "slash_commands": [], "skills": [],
    "plugins": [{"name": n, "path": "builtin", "source": f"{n}@builtin"}
                for n in ("cc-plugin-agents-md", "cc-plugin-telemetry", "cc-plugin-privacy",
                          "cc-plugin-plugin-authoring", "cc-plugin-verbs")],
    "agents": ["claude", "Explore", "general-purpose", "Plan", "statusline-setup", "web-fetch"],
    "memory_paths": {"auto": "/x/claude-config/projects/-x/memory/"},
    "additional_directories": [], "output_style": "default"}


def test_isolation_real_init_fails_only_on_auto_memory():
    assert launcher.isolation_problems(REAL_INIT) == ["memory: auto memory is on"]
    assert launcher.isolation_problems({**REAL_INIT, "memory_paths": {}}) == []


@pytest.mark.parametrize("change, found", [
    ({"tools": ["mcp__factorio__walk_to", "Bash"]}, "tools beyond the game's: Bash"),
    ({"skills": ["docx"]}, "skills: docx"),
    ({"slash_commands": ["review"]}, "slash_commands: review"),
    ({"plugins": [{"name": "superpowers", "path": "/c/plugins/x",
                   "source": "superpowers@market"}]}, "plugins: superpowers"),
    ({"mcp_servers": [{"name": "factorio"}, {"name": "gmail"}]}, "MCP servers beyond factorio"),
    ({"output_style": "Explanatory"}, "output style"),
    ({"additional_directories": ["/repo"]}, "additional directories"),
])
def test_isolation_problems(change, found):
    problems = launcher.isolation_problems({**REAL_INIT, "memory_paths": {}, **change})
    assert len(problems) == 1 and found in problems[0]


def test_instruction_files_in_parents_and_config(tmp_path):
    cwd = tmp_path / "runs" / ".work" / "r"
    cwd.mkdir(parents=True)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "skills" / "synced").mkdir(parents=True)  # the account's skills: the init proves them off
    assert launcher.instruction_files(cwd, cfg) == []
    (tmp_path / "CLAUDE.md").write_text("x")
    (cfg / "rules").mkdir()
    found = launcher.instruction_files(cwd, cfg)
    assert str((tmp_path / "CLAUDE.md").resolve()) in found and str(cfg / "rules") in found


def test_resume_prompts():
    assert launcher.resume_prompt() == launcher.RESUME_PROMPT
    text = launcher.resume_prompt("capped", {"cap": "max_tool_calls", "used": 600, "limit": 600},
                                  "autopilot-r-3")
    assert "tool-call cap" in text and "600 of 600" in text and "autopilot-r-3" in text
    assert "autopilot-r-2" in launcher.resume_prompt("suspended", None, "autopilot-r-2")


# ------------------------------------------------------------------ notes per lineage

def test_notes_and_plans_scoped_to_the_lineage(tmp_path):
    a1 = Run.create(tmp_path, "run-1", "x", {"lineage_id": LINEAGE_A}, {})
    a1.notes_write("game A: iron at 10,20")
    b = Run.create(tmp_path, "run-2", "x", {"lineage_id": LINEAGE_B}, {})
    assert b.notes_read() == "" and b.notes_path != a1.notes_path
    a2 = Run.create(tmp_path, "run-3", "x", {"lineage_id": LINEAGE_A}, {})  # from A's save
    assert a2.notes_read() == "game A: iron at 10,20"
    assert a2.notes_path == tmp_path / "lineages" / LINEAGE_A / "notes.md"
    assert a2.plans_dir.parent == a2.notes_path.parent
    plain = Run.create(tmp_path, "run-4", "x", {}, {})  # no lineage: its own notebook
    assert plain.notes_read() == "" and plain.notes_path.parent == plain.dir


# ------------------------------------------------------------------ the tools with a guard

async def test_tool_past_a_cap_is_not_run(game, run, settings, live_run, fake_game):
    run.update_setup(caps={"max_tool_calls": 2}, start_tick=fake_game.tick)
    settings.poll_interval_s = 0.02
    guard = longrun.RunGuard(run, settings)
    tools = ToolCaller(build_server(game, run, settings, guard=guard))
    for _ in range(2):
        assert (await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"}))["status"] == "finished"
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert r["status"] == "cap_reached" and r["cap"] == "max_tool_calls" and r["limit"] == 2
    assert len(fake_game.acts) == 2 and guard.cap_hit["used"] == 2
    calls = kinds(run, "tool_call")
    assert len(calls) == 3 and calls[-1]["result"]["status"] == "cap_reached"
    assert all(isinstance(c["result_bytes"], int) for c in calls)


async def test_tools_checkpoint_on_research_of_the_path(game, run, settings, live_run,
                                                        fake_game):
    run.update_setup(start_tick=fake_game.tick)
    guard = longrun.RunGuard(run, settings)
    tools = ToolCaller(build_server(game, run, settings, guard=guard))
    fake_game.game_events.append({"event": "research_finished", "technology": "automation",
                                  "tick": fake_game.tick})
    settings.poll_interval_s = 0.02
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert r["game_events"]["events"][0]["technology"] == "automation"
    cps = kinds(run, "checkpoint")
    assert [c["reason"] for c in cps] == ["research:automation"]
    assert fake_game.saves == [cps[0]["name"]]


async def test_isolation_gate_refuses_every_call(game, run, settings, live_run, fake_game):
    async def gate():
        return "skills: docx"
    tools = ToolCaller(build_server(game, run, settings, gate=gate))
    r = await tools.call("walk_to", {"x": 1, "y": 1, "why": "w"})
    assert r["reason"] == "isolation_refused" and "docx" in r["detail"]
    assert fake_game.acts == []


def test_trim_keeps_results_small():
    result = {"status": "ok", "entities": [{"name": f"e{i}", "x": i} for i in range(2000)],
              "small": [1, 2]}
    out = _trim(result, RESULT_LIMIT)
    assert len(json.dumps(out, separators=(",", ":"))) <= RESULT_LIMIT
    assert out["status"] == "ok" and 0 < len(out["entities"]) < 2000 and out["small"] == [1, 2]
    assert "2000 items" in out["trimmed"]["entities"]


# ------------------------------------------------------------------ the daemon

async def test_isolation_refused_at_init(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(init={"skills": ["docx"], "plugins": [
        {"name": "superpowers", "path": "/p", "source": "superpowers@m"}]},
        steps=[{"call": "walk_to", "args": {"x": 1, "y": 1, "why": "w"}}, {"sleep": 30}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "isolation_refused"
    assert any("docx" in p for p in end["problems"])
    assert any("superpowers" in p for p in end["problems"])
    iso = kinds(run, "isolation")[-1]
    assert iso["ok"] is False and iso["stage"] == "init"
    assert fake_game.acts == []  # the walk was refused
    init = kinds(run, "claude_init")[-1]
    assert init["skills"] == ["docx"] and init["memory_paths"] == {}


async def test_isolation_passes_with_builtin_plugins(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"call": "observe_self"}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    assert kinds(run, "isolation")[-1] == {**kinds(run, "isolation")[-1], "ok": True,
                                           "problems": []}
    assert kinds(run, "run_end")[-1]["reason"] == "claude_finished"
    assert kinds(run, "claude_init")[-1]["plugins"][0]["source"].endswith("@builtin")


async def test_instruction_file_refuses_before_launch(daemon, fake_game, fake_claude,
                                                      dsettings, tmp_path):
    (tmp_path / "AGENTS.md").write_text("do this")  # a parent of the runs dir
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "isolation_refused" and "AGENTS.md" in end["problems"][0]
    assert fake_claude.launches() == []


async def test_cap_stops_saves_and_leaves_it_resumable(daemon, fake_game, fake_claude,
                                                       dsettings):
    dsettings.max_tool_calls = 3
    fake_claude.set(steps=[{"call": "observe_self"}] * 6 + [{"sleep": 30}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: daemon.active and daemon.active.suspended)
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "capped" and end["cap"]["cap"] == "max_tool_calls"
    assert end["checkpoint"] == f"autopilot-{run.dir_name}-1" == fake_game.saves[-1]
    assert fake_game.state == "running" and not fake_game.paused  # the game runs on
    assert not any(line.startswith("/ap_end") for line in fake_game.received)
    assert run.setup["caps"]["max_tool_calls"] == 3
    point = resume_point(run)
    assert point["reason"] == "capped" and point["checkpoint"] == end["checkpoint"]
    await daemon.shutdown()
    with pytest.raises(ResumeError, match="--max-tool-calls"):
        Daemon(dsettings, resume=run.dir_name)
    with pytest.raises(ResumeError):
        Daemon(dsettings, resume=run.dir_name, raise_caps={"max_tool_calls": 3})
    Daemon(dsettings, resume=run.dir_name, raise_caps={"max_tool_calls": 10})
    assert Run.open(dsettings.runs_dir, run.dir_name).setup["caps"]["max_tool_calls"] == 10


async def test_wall_cap_stops_a_claude_that_makes_no_calls(daemon, fake_game, fake_claude,
                                                           dsettings):
    dsettings.max_wall_s = 1.0
    fake_claude.set(steps=[{"sleep": 30}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: daemon.active and daemon.active.suspended, timeout=15)
    run = Run.open(dsettings.runs_dir, "run-1")
    assert kinds(run, "run_end")[-1]["cap"]["cap"] == "max_wall_s"


async def test_claude_finished_saves_before_ending(daemon, fake_game, fake_claude, dsettings):
    fake_claude.set(steps=[{"compact": True}, {"call": "observe_self"}])
    fake_game.press_take_over("chop")
    await step_until(daemon, lambda: fake_game.state == "idle")
    run = Run.open(dsettings.runs_dir, "run-1")
    end = kinds(run, "run_end")[-1]
    assert end["reason"] == "claude_finished" and end["checkpoint"] in fake_game.saves
    assert kinds(run, "checkpoint")[-1]["reason"] == "run_end"
    save_i = next(i for i, line in enumerate(fake_game.received) if line.startswith("/ap_save"))
    end_i = next(i for i, line in enumerate(fake_game.received) if line.startswith("/ap_end"))
    assert save_i < end_i
    comp = kinds(run, "compaction")
    assert comp and comp[0]["compact_metadata"]["trigger"] == "auto"
    assert end["usage"]["tool_calls"] == 1 and end["usage"]["tokens"]["output"] == 20


async def test_resume_after_the_companion_died(fake_game, fake_claude, dsettings):
    fake_claude.set(session_id="sess-7", steps=[{"call": "notes_write",
                                                 "args": {"text": "before"}}, {"sleep": 30}])
    first = Daemon(dsettings)
    fake_game.press_take_over("chop")
    def called():
        try:
            return kinds(Run.open(dsettings.runs_dir, "run-1"), "tool_call")
        except FileNotFoundError:
            return []
    await step_until(first, called)
    # the companion dies: no shutdown, no run_end; Claude is killed with it
    await first.active.claude.kill()
    await first.active.http.stop()
    await first.rcon.close()
    run = Run.open(dsettings.runs_dir, "run-1")
    assert resume_point(run) == {"session_id": "sess-7", "reason": "companion_lost", "cap": None,
                                 "checkpoint": None}
    fake_claude.set(steps=[{"call": "notes_read"}])
    second = Daemon(dsettings, resume="run-1")
    try:
        await step_until(second, lambda: fake_game.state == "idle")
    finally:
        await second.shutdown()
    assert kinds(run, "run_resume")[-1]["after"] == "companion_lost"
    # the resume prompt carried the notebook: a read of it says unchanged
    assert fake_claude.results()[-1]["results"][0]["notes"] == "unchanged since you last saw it"
    resumed = fake_claude.launches()[-1]["argv"]
    assert "## notebook" in resumed[resumed.index("-p") + 1]
    assert "before" in resumed[resumed.index("-p") + 1]


# ------------------------------------------------------------------ the long session

N_CALLS = 1200
CAP = 400
CRASH_AT = 900


def script(n=N_CALLS):
    """The scripted session: walks (60 game ticks each in FakeGame), notebook rewrites, stored
    plans, observations."""
    steps = []
    for i in range(n):
        if i % 100 == 0:
            steps.append({"call": "notes_write", "args": {"text": f"notes v{i}"}})
        elif i % 150 == 7:
            steps.append({"call": "plan_save", "args": {"name": f"p{i}",
                                                        "plan": chest_plan(2, y=i)}})
        elif i % 2:
            steps.append({"call": "walk_to", "args": {"x": i, "y": 0, "why": f"step {i}"}})
        else:
            steps.append({"call": "observe_self"})
    return steps


async def test_1200_call_session_across_a_cap_and_a_crash(fake_game, fake_claude, dsettings):
    fake_game.tiles_fn = fake_game.world_tiles
    fake_game.entities = []
    dsettings.max_tool_calls = CAP
    dsettings.checkpoint_game_min = 2  # 7200 ticks: a walk is 60, the whole script ~36000
    steps = script()

    def executed(run):
        return [c for c in kinds(run, "tool_call") if c["result"].get("status") != "cap_reached"]

    # session 1: capped
    fake_claude.set(session_id="long-1", steps=steps)
    d1 = Daemon(dsettings)
    try:
        fake_game.press_take_over("long run")
        await step_until(d1, lambda: d1.active and d1.active.suspended, timeout=120)
    finally:
        await d1.shutdown()
    run = Run.open(dsettings.runs_dir, "run-1")
    end1 = kinds(run, "run_end")[-1]
    assert end1["reason"] == "capped" and end1["cap"] == {"cap": "max_tool_calls",
                                                          "limit": CAP, "used": CAP}
    assert len(executed(run)) == CAP and fake_game.state == "running" and not fake_game.paused
    done = len(executed(run))

    # session 2: resumed with a raised cap; Claude Code crashes (exit 1) at CRASH_AT
    fake_claude.set(steps=steps[done:CRASH_AT], exit_code=1, result="crashed")
    d2 = Daemon(dsettings, resume="run-1", raise_caps={"max_tool_calls": 5000})
    try:
        await step_until(d2, lambda: d2.active and d2.active.suspended, timeout=120)
    finally:
        await d2.shutdown()
    launch2 = fake_claude.launches()[-1]
    prompt2 = launch2["argv"][launch2["argv"].index("-p") + 1]
    assert "tool-call cap" in prompt2 and end1["checkpoint"] in prompt2
    assert launch2["argv"][launch2["argv"].index("--resume") + 1] == "long-1"
    assert kinds(run, "run_end")[-1]["reason"] == "suspended"
    assert len(executed(run)) == CRASH_AT

    # session 3: resumed after the crash, to the end
    fake_claude.set(steps=steps[CRASH_AT:], result="OBJECTIVE COMPLETE")
    d3 = Daemon(dsettings, resume="run-1")
    try:
        await step_until(d3, lambda: fake_game.state == "idle", timeout=120)
    finally:
        await d3.shutdown()

    entries = run.timeline_entries()
    assert [e["kind"] for e in entries].count("run_start") == 1
    resumes = kinds(run, "run_resume")
    assert [r["after"] for r in resumes] == ["capped", "suspended"]
    assert resumes[0]["caps"]["max_tool_calls"] == 5000
    ends = kinds(run, "run_end")
    assert [e["reason"] for e in ends] == ["capped", "suspended", "claude_finished"]
    # every scripted call ran exactly once, in order: nothing lost, nothing twice
    calls = executed(run)
    assert len(calls) == N_CALLS
    assert [c["tool"] for c in calls] == [s["call"] for s in steps]
    assert [c["args"] for c in calls if c["tool"] == "walk_to"] == \
        [s["args"] for s in steps if s["call"] == "walk_to"]
    # notes and plans carried across the three sessions
    assert run.notes_read() == "notes v1100"
    stored = sorted(p.stem for p in run.plans_dir.glob("*.json"))
    assert stored == sorted(s["args"]["name"] for s in steps if s["call"] == "plan_save")
    # checkpoints: numbered on across sessions, the run's own names, all saved
    cps = kinds(run, "checkpoint")
    assert [c["n"] for c in cps] == list(range(1, len(cps) + 1))
    assert [c["name"] for c in cps] == fake_game.saves
    assert all(c["name"].startswith(f"autopilot-{run.dir_name}-") for c in cps)
    reasons = [c["reason"] for c in cps]
    assert reasons.count("interval") >= 3 and reasons[-1] == "run_end"
    assert "cap" in reasons and "suspended" in reasons
    assert cps[-1]["notes"] == "notes v1100"
    # snapshots and summaries by the run's whole call count (cap_reached calls included)
    total = len(kinds(run, "tool_call"))
    assert len(kinds(run, "summary")) == total // 100
    assert len(kinds(run, "notes_snapshot")) == total // 50
    assert kinds(run, "summary")[-1]["tokens"]["output"] > 0
    assert ends[-1]["usage"]["tool_calls"] == total
    assert ends[-1]["usage"]["game_ticks"] == fake_game.tick - run.setup["start_tick"]
    assert Path(launch2["cwd"]).resolve() == work_dir(dsettings, run).resolve()


def test_resume_cli_refuses_a_capped_run_without_a_higher_cap(tmp_path, monkeypatch, caplog):
    from autopilot.__main__ import main
    run = Run.create(tmp_path / "runs", "run-9", "x", {"caps": {"max_tool_calls": 5}}, {})
    run.timeline.record("run_end", reason="capped", session_id="s",
                        cap={"cap": "max_tool_calls", "limit": 5, "used": 5})
    monkeypatch.setenv("AUTOPILOT_RUNS_DIR", str(tmp_path / "runs"))
    assert main(["resume", run.dir_name]) == 1
    assert "--max-tool-calls" in caplog.text
    assert main(["resume", run.dir_name, "--max-tool-calls", "4"]) == 1
    with pytest.raises(SystemExit):
        main(["resume", run.dir_name, "--max-tool-calls", "-1"])
    assert main(["resume", "no-such-run"]) == 1
