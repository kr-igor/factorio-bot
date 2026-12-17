"""Area specialists (areas.py): settings, tool lists, the `specialist` tool, area notes, and
alerts that wake a specialist after the planner's call. Fake claude and fake game."""
import pytest

from autopilot import areas, delegate, launcher
from autopilot.config import Settings
from autopilot.delegate import EXECUTOR_TOOLS, Delegation
from autopilot.runs import Run
from autopilot.tools import build_server
from test_delegate import OBJ, DONE, play, planner_results
from test_fake_claude_judges import kinds


@pytest.fixture
def spec(dsettings):
    dsettings.specialists = areas.AREAS
    dsettings.specialist_model_id = "claude-haiku-5-5"
    dsettings.specialist_player = "claude"
    dsettings.delegate_grace_s = 1.0
    return dsettings


POWER = {"event": "power_short", "network": 3, "satisfaction": 0.4, "demand_w": 900000,
         "production_max_w": 360000, "minutes": 1, "position": {"x": 5, "y": 5}}


# ------------------------------------------------------------------ settings and watch


def test_parse_areas():
    assert areas.parse_areas(None) == () and areas.parse_areas("off") == ()
    assert areas.parse_areas("all") == areas.AREAS
    assert areas.parse_areas("power, defense,power") == ("power", "defence")
    with pytest.raises(ValueError):
        areas.parse_areas("trains")


def test_env_settings():
    s = Settings.from_env({"AUTOPILOT_SPECIALISTS": "power,research",
                           "AUTOPILOT_SPECIALIST": "claude:claude-haiku-5-5",
                           "AUTOPILOT_SPECIALIST_AUTO": "0",
                           "AUTOPILOT_SPECIALIST_COOLDOWN_S": "30"})
    assert s.specialists == ("power", "research") and not s.specialist_auto
    assert s.specialist_cooldown_s == 30
    sp = s.specialist_settings()
    assert sp.claude_model == "claude-haiku-5-5" and sp.executor_settings() is None
    plain = Settings.from_env({})
    assert plain.specialists == () and plain.specialist_settings().claude_model == plain.claude_model
    ex = Settings.from_env({"AUTOPILOT_EXECUTOR": "claude-haiku-5-5"})
    assert ex.specialist_settings().claude_model == "claude-haiku-5-5"  # the executor's model


def test_watch_cooldown_and_take():
    now = [1000.0]
    w = areas.AreaWatch(("power", "research"), cooldown_s=60, clock=lambda: now[0])
    w.add({"events": [{"event": "built"}, POWER, {"event": "research_finished"}]})
    assert w.due() == "power" and w.take("power") == POWER
    assert w.due() == "research"
    w.ended("research")
    assert w.due() is None
    w.add({"events": [{"event": "research_finished"}]})
    assert w.due() is None  # cooling down
    now[0] += 61
    assert w.due() == "research"


def test_alert_text_is_short():
    t = areas.alert_text({"event": "attacked", "junk": "x" * 2000})
    assert t.startswith("Alert from the game: attacked") and len(t) < 600


# ------------------------------------------------------------------ tools and prompt


async def names(server):
    return {t.name for t in await server.list_tools()}


async def test_tool_lists(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    planner = await names(build_server(game, run, spec, delegation=d))
    assert "specialist" in planner and "delegate" not in planner and "area_notes" not in planner
    power = await names(build_server(game, run, spec, role="specialist", delegation=d,
                                     area="power"))
    research = await names(build_server(game, run, spec, role="specialist", delegation=d,
                                        area="research"))
    assert "area_notes" in power and "calc_rates" in power and "set_research" not in power
    assert {"set_research", "calc_research", "area_notes"} <= research
    for banned in ("notes_write", "goal", "decide", "specialist", "delegate", "lesson"):
        assert banned not in power and banned not in research
    for trimmed in ("set_train_stop", "place_ghost", "belt_line"):
        assert trimmed not in power and trimmed not in research
    assert power <= set(EXECUTOR_TOOLS) | set(areas.EXTRA_TOOLS["power"]) | {"area_notes"}


async def test_no_specialists_no_tool(tools):
    assert "specialist" not in {t.name for t in await tools.list_tools()}
    assert "Specialists" not in launcher.render_system_prompt("x")


def test_prompts():
    text = launcher.render_system_prompt("x", specialists=("power", "defence"))
    assert "**Specialists.**" in text and "power, defence" in text and "wake" in text
    quiet = launcher.render_system_prompt("x", specialists=("power",), specialist_auto=False)
    assert "wake" not in quiet
    p = launcher.render_specialist_prompt("power")
    assert "power specialist" in p and "{" not in p and "area_notes" in p


async def test_arguments_are_checked(game, run, spec):
    spec.specialists = ("power",)
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, delegation=d)
    for args in ({"area": "research", "task": "x"}, {"area": "power", "task": ""},
                 {"area": "power", "task": "x", "max_calls": 500}):
        r = await server.dispatch("specialist", args)
        assert r["status"] == "error" and r["reason"] == "bad_args", args


async def test_area_notes_limit(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, role="specialist", delegation=d, area="power")
    r = await server.dispatch("area_notes", {"text": "x" * 3001})
    assert r["reason"] == "notes_too_long"
    r = await server.dispatch("area_notes", {"text": "boilers at 10,10"})
    assert r["status"] == "ok" and run.area_notes_read("power") == "boilers at 10,10"
    assert run.area_notes_read("research") == ""
    r = await server.dispatch("area_notes", {"notes": "boilers at 20,20"})  # the alias
    assert r["status"] == "ok" and run.area_notes_read("power") == "boilers at 20,20"
    for args in ({}, {"text": "  "}):
        r = await server.dispatch("area_notes", args)
        assert r["reason"] == "bad_args" and "text" in r["detail"], args
    assert run.area_notes_read("power") == "boilers at 20,20"


async def test_a_research_alert_is_short_and_stays_in_its_area(daemon, fake_game, fake_claude,
                                                                spec):
    fake_game.game_events.append({"event": "research_finished", "technology": "logistics"})
    fake_claude.set(steps=[{"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[], result="DONE queued automation")
    run = await play(daemon, fake_game, spec)
    first = fake_claude.launches("specialist:research")[0]["argv"]
    brief = first[first.index("-p") + 1]
    assert "Call budget: 15" in brief and "supply area" in brief
    start = [e for e in kinds(run, "delegation") if e["stage"] == "start"][0]
    assert start["max_calls"] == 15 and "labs have" not in start["done_when"]


# ------------------------------------------------------------------ end to end (fake claude)


async def test_the_planner_hands_an_area_to_its_specialist(daemon, fake_game, fake_claude, spec):
    fake_claude.set(steps=[{"call": "specialist", "args": {"area": "power",
                                                           "task": "add two steam engines"}}],
                    result=DONE)
    fake_claude.set_executor(steps=[{"call": "power"},
                                    {"call": "area_notes", "args": {"text": "engines at 0,0"}}],
                             result="DONE added them")
    run = await play(daemon, fake_game, spec)
    r = planner_results(fake_claude)[0]
    assert r["area"] == "power" and r["status"] == "done" and r["report"] == "DONE added them"
    launch = fake_claude.launches("specialist:power")[0]["argv"]
    arg = lambda flag: launch[launch.index(flag) + 1]  # noqa: E731
    assert arg("--model") == "claude-haiku-5-5"
    first = arg("-p")
    assert first.startswith("Area: power") and "Task: add two steam engines" in first
    assert "(none yet)" in first and "Call budget: 100" in first
    assert "power specialist" in open(arg("--system-prompt-file")).read()
    assert run.area_notes_read("power") == "engines at 0,0"
    calls = [(c["tool"], c.get("agent")) for c in kinds(run, "tool_call")]
    assert ("area_notes", "specialist:power") in calls
    ends = [e for e in kinds(run, "delegation") if e["stage"] == "end"]
    assert ends[-1]["area"] == "power" and ends[-1]["status"] == "done"
    assert (run.dir / "transcript-specialist-power.jsonl").exists()


async def test_an_alert_wakes_the_specialist(daemon, fake_game, fake_claude, spec):
    fake_game.game_events.append(POWER)
    fake_claude.set(steps=[{"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "power"}], result="DONE refuelled the boilers")
    run = await play(daemon, fake_game, spec)
    results = planner_results(fake_claude)
    woke = [r["specialist"] for r in results if "specialist" in r]
    assert len(woke) == 1 and woke[0]["area"] == "power" and woke[0]["status"] == "done"
    first = fake_claude.launches("specialist:power")[0]["argv"]
    brief = first[first.index("-p") + 1]
    assert "Alert from the game: power_short" in brief and "satisfaction" in brief
    alert = kinds(run, "specialist_alert")
    assert alert and alert[0]["area"] == "power"


async def test_a_research_alert_waits_for_idle_research(daemon, fake_game, fake_claude, spec):
    fake_game.research_queue = ["automation"]
    fake_game.game_events.append({"event": "research_finished", "technology": "logistics"})
    fake_claude.set(steps=[{"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[], result="DONE")
    run = await play(daemon, fake_game, spec)
    assert not fake_claude.launches("specialist:research") and not kinds(run, "specialist_alert")


async def test_auto_off_means_no_wake(daemon, fake_game, fake_claude, spec):
    spec.specialist_auto = False
    fake_game.game_events.append(POWER)
    fake_claude.set(steps=[{"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[], result="DONE")
    await play(daemon, fake_game, spec)
    assert not fake_claude.launches("specialist:power")


def test_area_notes_are_free_and_the_budget_warns(game, run):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    d.area, d.max_calls = "power", 5
    d.after_call("scan", {"status": "ok"})
    assert d.budget_low() is None
    d.after_call("scan", {"status": "ok"})
    assert "3 call(s)" in d.budget_low() and "area_notes" in d.budget_low()
    for _ in range(3):
        d.after_call("scan", {"status": "ok"})
    assert d.budget_message("scan") and d.budget_message("area_notes") is None
    d.after_call("area_notes", {"status": "ok"})
    assert d.calls == 5


async def test_the_start_fingerprint_matches_a_resume(daemon, fake_game, fake_claude, spec):
    fake_claude.set(steps=[{"call": "observe_self"}], result=DONE)
    run = await play(daemon, fake_game, spec)
    assert "**Specialists.**" in (run.dir / "system-prompt.md").read_text()
    sha = run.setup["prompt_tools_sha256"]
    assert "**Looking.**" in (run.dir / "system-prompt.md").read_text()
    prompt = launcher.render_system_prompt(run.objective, specialists=tuple(spec.specialists),
                                           look=True)
    assert sha == launcher.prompt_tools_sha256(prompt, await daemon._tool_definitions(False))


# ------------------------------------------------------------------ the lean planner


async def test_a_lean_planner_has_no_hands(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None)
    planner = await names(build_server(game, run, spec, delegation=d))
    assert not planner & set(delegate.HANDS_TOOLS)
    assert {"delegate", "place", "build_plan", "scan", "do"} <= planner
    r = await build_server(game, run, spec, delegation=d).dispatch(
        "do", {"steps": [{"tool": "craft", "args": {"recipe": "iron-gear-wheel", "count": 5}}], "why": "w"})
    assert r["reason"] == "bad_args" and "delegate" in r["detail"]
    executor = await names(build_server(game, run, spec, role="executor", delegation=d))
    assert set(delegate.HANDS_TOOLS) <= executor
    spec.planner_lean = False
    assert set(delegate.HANDS_TOOLS) <= await names(build_server(game, run, spec, delegation=d))
    solo = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    spec.planner_lean = True  # no executor: the planner keeps its hands
    assert set(delegate.HANDS_TOOLS) <= await names(build_server(game, run, spec, delegation=solo))


def test_lean_setting_and_prompt():
    assert Settings.from_env({}).planner_lean
    assert not Settings.from_env({"AUTOPILOT_PLANNER_LEAN": "0"}).planner_lean
    lean = launcher.render_system_prompt("x", split=True, lean=True)
    assert launcher.LEAN_PARAGRAPH in lean
    assert launcher.LEAN_PARAGRAPH not in launcher.render_system_prompt("x", split=True)


# ------------------------------------------------------------------ alerts a specialist couldn't fix

STONE = {"event": "supply_short", "item": "stone", "produced_per_s": 0, "demand_per_s": 3.75}


def test_a_blocked_alert_goes_to_the_planner_until_quiet_ends():
    now = [0.0]
    w = areas.AreaWatch(("supply",), cooldown_s=0, clock=lambda: now[0], quiet_s=600)
    w.add({"events": [STONE]})
    assert w.due() == "supply" and w.take("supply") == STONE
    w.ended("supply", "blocked", "BLOCKED  stone needs a new\n belt line from the chest")
    now[0] = 60
    w.add({"events": [STONE]})
    assert w.due() is None
    notes = w.take_for_planner()
    assert len(notes) == 1 and notes[0]["area"] == "supply" and notes[0]["alert"]["item"] == "stone"
    assert "BLOCKED" in notes[0]["note"] and "new belt line from the chest" in notes[0]["note"]
    assert w.take_for_planner() == []
    w.add({"events": [{**STONE, "item": "coal"}]})  # another item still wakes it
    assert w.due() == "supply"
    w.take("supply")
    w.ended("supply", "done", "DONE")
    now[0] = 700  # quiet over
    w.add({"events": [STONE]})
    assert w.due() == "supply"


def test_done_is_not_quiet_and_a_handover_clears_quiet():
    w = areas.AreaWatch(("supply",), cooldown_s=0, clock=lambda: 0.0)
    w.add({"events": [STONE]})
    w.take("supply")
    w.ended("supply", "done", "DONE")
    w.add({"events": [STONE]})
    assert w.due() == "supply"
    w.take("supply")
    w.ended("supply", "budget", "BUDGET")
    w.add({"events": [STONE]})
    assert w.due() is None and w.take_for_planner()
    w.handed_over("supply")
    w.add({"events": [STONE]})
    assert w.due() == "supply"


async def test_the_planner_gets_area_alerts_and_no_specialist_starts(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, delegation=d)
    w = server.watch
    w.cooldown_s = 0
    w.quiet[areas.alert_key("supply", STONE)] = (w.clock() + 600, "blocked", "BLOCKED needs a line")
    game.pending_events.append(STONE)
    r = await server.dispatch("observe_self", {})
    assert r["area_alerts"][0]["area"] == "supply" and "needs a line" in r["area_alerts"][0]["note"]
    assert "specialist" not in r and not d.busy and w.due() is None



def test_specialists_get_100_calls_and_a_90k_context():
    s = Settings.from_env({})
    assert s.specialist_calls == 100 and s.specialist_context_tokens == 90_000
    assert delegate.MAX_CALLS == 200
    s = Settings.from_env({"AUTOPILOT_SPECIALIST_CALLS": "60", "AUTOPILOT_SPECIALIST_CONTEXT": "90000"})
    assert s.specialist_calls == 60 and s.specialist_context_tokens == 90_000


def test_one_area_can_have_its_own_model():
    s = Settings.from_env({"AUTOPILOT_SPECIALISTS": "all", "AUTOPILOT_SPECIALIST": "claude-haiku-5-5",
                           "AUTOPILOT_SPECIALIST_POWER": "claude-sonnet-5-5"})
    assert s.specialist_settings("power").claude_model == "claude-sonnet-5-5"
    assert s.specialist_settings("supply").claude_model == "claude-haiku-5-5"
    assert s.specialist_settings("power").executor_model_id is None
    s = Settings.from_env({"AUTOPILOT_SPECIALISTS": "all", "AUTOPILOT_EXECUTOR": "claude-haiku-5-5",
                           "AUTOPILOT_SPECIALIST_DEFENCE": "claude:claude-sonnet-5-5"})
    assert s.specialist_settings("defence").claude_model == "claude-sonnet-5-5"
    assert s.specialist_settings("research").claude_model == "claude-haiku-5-5"  # the executor's


async def test_the_power_specialist_launches_on_its_own_model(daemon, fake_game, fake_claude, spec):
    spec.specialist_area_models = {"power": (None, "claude-sonnet-5-5")}
    fake_game.game_events.append(POWER)
    fake_claude.set(steps=[{"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "power"}], result="DONE")
    await play(daemon, fake_game, spec)
    argv = fake_claude.launches("specialist:power")[0]["argv"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"


# ------------------------------------------------------------------ every alert has an owner

def test_every_game_event_has_an_area_or_is_news():
    import re
    from pathlib import Path
    mod = Path(__file__).resolve().parents[2] / "mod" / "claude-autopilot"
    names = set()
    for f in [mod / "control.lua", *(mod / "scripts").glob("*.lua")]:
        names |= set(re.findall(r'event = "([a-z_]+)"', f.read_text()))
    assert len(names) >= 20
    owned = {e for ev in areas.TRIGGERS.values() for e in ev}
    assert not owned & set(areas.NEWS_ONLY)
    assert names - owned - set(areas.NEWS_ONLY) == set(), "a game event with no owner"


def test_a_power_alert_says_how_short_generation_is():
    t = areas.alert_text({"event": "power_low", "demand_w": 24_300_000, "production_max_w": 14_400_000})
    assert "Demand 24.3 MW, max generation 14.4 MW: 9.9 MW short." in t and "stopgap" in t
    assert "MW" not in areas.alert_text({"event": "power_low"}).split("Event:")[0]


def test_contamination_wakes_supply_with_its_own_done():
    assert areas.area_of({"event": "belt_contaminated"}, areas.AREAS) == "supply"
    e = {"event": "belt_contaminated", "item": "coal"}
    assert "clear" in areas.alert_done("supply", e) and "suspects" in areas.alert_text(e)
    assert areas.alert_done("supply", {"event": "supply_short"}) == areas.ALERT_DONE["supply"]


WEAK = {"networks": [{"network": 2, "satisfaction": 0.15, "demand_w": 24_000_000,
                      "production_max_w": 1_800_000}]}


async def test_power_first_keeps_a_supply_alert_waiting(game, run, spec, fake_game, live_run):
    fake_game.power_reply = WEAK
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, delegation=d)
    server.watch.cooldown_s = 0
    server.watch.add({"events": [STONE]})
    assert await server._wake_specialist(0.0) is None
    assert server.watch.due() == "supply" and not d.busy  # still pending, nothing started
    assert await server._verify("power") and "0.15" in await server._verify("power")


async def test_a_done_power_specialist_is_checked(daemon, fake_game, fake_claude, spec):
    fake_game.power_reply = WEAK
    fake_game.game_events.append(POWER)
    fake_claude.set(steps=[{"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "power"}], result="DONE refuelled")
    run = await play(daemon, fake_game, spec)
    woke = [r["specialist"] for r in planner_results(fake_claude) if "specialist" in r]
    assert woke and woke[0]["check"]["ok"] is False and "0.15" in woke[0]["check"]["detail"]
    checks = [e for e in kinds(run, "delegation") if e["stage"] == "check"]
    assert checks and checks[0]["area"] == "power"


# ------------------------------------------------------------------ supply triage (ap_trace)

GEARS = {"event": "supply_short", "item": "iron-gear-wheel", "machines": 6,
         "at": {"x": 12.5, "y": -40.5}, "produced_per_s": 0, "demand_per_s": 4.5}
NO_MAKER = {"verdict": {"verdict": "no_producer", "item": "iron-gear-wheel",
                        "why": "iron-gear-wheel: 0 making it, 4.5/s wanted",
                        "detail": {"used_by": 6, "demand_per_s": 4.5}},
            "tree": {"item": "iron-gear-wheel", "case": "no_producer",
                     "made_by": {"machines": 0, "working": 0, "rate_per_s_max": 0},
                     "used_by": {"machines": 6, "demand_per_s": 4.5, "waiting": 6}}}
STARVED_BELT = {"verdict": {"verdict": "producers_idle_inputs", "item": "iron-gear-wheel",
                            "missing": "iron-plate",
                            "stops_at": {"item": "iron-plate", "case": "delivery"},
                            "why": "iron-gear-wheel: 3 making it (0 working); they wait for "
                                   "inputs; the chain stops at iron-plate (delivery)"},
                "tree": {"item": "iron-gear-wheel", "case": "producers_idle_inputs",
                         "made_by": {"machines": 3, "working": 0, "waiting": {"iron-plate": 3},
                                     "rate_per_s_max": 1.5},
                         "short_of": [{"item": "iron-plate", "case": "delivery",
                                       "delivered_by": [{"kind": "belt", "at": {"x": 5, "y": 3},
                                                         "state": "starved"}]}]}}


def test_production_need_reads_the_verdict_and_where_the_chain_stops():
    assert areas.production_need(NO_MAKER) == {
        "item": "iron-gear-wheel", "verdict": "no_producer",
        "detail": {"why": NO_MAKER["verdict"]["why"], "used_by": 6, "demand_per_s": 4.5}}
    assert areas.production_need(STARVED_BELT) is None
    deep = {"verdict": {**STARVED_BELT["verdict"], "stops_at": {
        "item": "iron-plate", "case": "too_few_producers",
        "detail": {"machines_needed": 20, "machines": 2}}}}
    need = areas.production_need(deep)
    assert need["verdict"] == "too_few_producers" and need["item"] == "iron-gear-wheel"
    assert need["detail"]["stops_at"]["detail"]["machines_needed"] == 20
    for bad in (None, {}, {"verdict": "ok"}, {"verdict": {"verdict": "ok", "item": "x"}}):
        assert areas.production_need(bad) is None
    text = areas.trace_text({**STARVED_BELT, "tick": 5})
    assert "trace" in text and "starved" in text and '"tick"' not in text


async def test_a_shortage_nothing_makes_goes_to_the_planner_not_the_specialist(game, run, spec,
                                                                                fake_game, live_run):
    fake_game.trace_reply = {"iron-gear-wheel": NO_MAKER}
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, delegation=d)
    w = server.watch
    w.cooldown_s = 0
    game.pending_events.append(GEARS)
    r = await server.dispatch("observe_self", {})
    need = r["needs_production"]
    assert need["item"] == "iron-gear-wheel" and need["verdict"] == "no_producer"
    assert need["detail"]["demand_per_s"] == 4.5 and "0 making it" in need["detail"]["why"]
    assert "specialist" not in r and not d.busy and w.due() is None
    assert fake_game.trace_calls[-1] == {"item": "iron-gear-wheel", "x": 12.5, "y": -40.5}
    triage = kinds(run, "specialist_triage")
    assert triage and triage[0]["needs_production"]["verdict"] == "no_producer"
    assert not kinds(run, "specialist_alert")
    # the same alert again while quiet: no news, no wake, no new trace
    calls = len(fake_game.trace_calls)
    game.pending_events.append(GEARS)
    r = await server.dispatch("observe_self", {})
    assert "needs_production" not in r and "area_alerts" not in r and "specialist" not in r
    assert w.due() is None and len(fake_game.trace_calls) == calls


async def test_producers_idle_on_inputs_wake_the_specialist_with_the_trace(daemon, fake_game,
                                                                          fake_claude, spec):
    fake_game.trace_reply = {"iron-gear-wheel": STARVED_BELT}
    fake_game.game_events.append(GEARS)
    fake_claude.set(steps=[{"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "trace", "args": {"item": "iron-gear-wheel"}}],
                             result="DONE the plate belt is fed again")
    run = await play(daemon, fake_game, spec)
    results = planner_results(fake_claude)
    assert not any("needs_production" in r for r in results)
    woke = [r["specialist"] for r in results if "specialist" in r]
    assert woke and woke[0]["area"] == "supply"
    first = fake_claude.launches("specialist:supply")[0]["argv"]
    brief = first[first.index("-p") + 1]
    assert "Alert from the game: supply_short" in brief
    assert "`trace` of the item" in brief and "producers_idle_inputs" in brief
    assert '"state":"starved"' in brief
    assert kinds(run, "specialist_alert") and not kinds(run, "specialist_triage")


async def test_planner_alerts_are_capped_and_elided_when_unchanged(game, run, spec):
    from autopilot import tools as tools_mod
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, spec, delegation=d)
    w = server.watch
    for i in range(8):
        w.for_planner[("supply", "supply_short", f"i{i}")] = {
            "area": "supply", "alert": {"event": "supply_short", "item": f"i{i}"},
            "note": f"{i} min ago"}
    r = await server.dispatch("observe_self", {})
    assert len(r["area_alerts"]) == 6 and r["area_alerts"][-1] == {"more": 3}
    for i in range(8):
        w.for_planner[("supply", "supply_short", f"i{i}")] = {
            "area": "supply", "alert": {"event": "supply_short", "item": f"i{i}"},
            "note": f"{i + 1} min ago"}
    r = await server.dispatch("observe_self", {})
    assert r["area_alerts"] == tools_mod.UNCHANGED
    w.needs += [{"item": f"n{i}", "verdict": "no_producer"} for i in range(7)]
    r = await server.dispatch("observe_self", {})
    assert len(r["needs_production"]) == 6 and r["needs_production"][-1] == {"more": 2}
