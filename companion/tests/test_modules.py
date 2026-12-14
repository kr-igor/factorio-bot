"""Modules (modules.py): named map regions that partition the supply specialist's work. The
store and its checks, routing events and tasks by position, per-module alert slots and
cool-downs, the planner's `modules` tool, a module session's brief, notes, lessons and default
reads. Fake game and fake claude."""
import json

import pytest

from autopilot import areas, launcher, lessons
from autopilot import modules as M
from autopilot.delegate import Delegation
from autopilot.tools import build_server
from test_areas import spec  # noqa: F401 - the fixture
from test_delegate import DONE, play, planner_results
from test_fake_claude_judges import kinds

IRON = M.make("iron", [0, 0, 40, 30], makes=["iron-plate"], takes=["iron-ore"])
GEARS = M.make("gears", [100, 0, 140, 40], makes=["iron-gear-wheel"])
INNER = M.make("inner", [10, 10, 20, 20])


# ------------------------------------------------------------------ the store

def test_make_checks_its_arguments():
    m = M.make("copper-1", {"x1": -10, "y1": -5.5, "x2": 10, "y2": 4})
    assert m.box == {"x1": -10, "y1": -5.5, "x2": 10, "y2": 4} and m.centre == (0, -0.75)
    assert m.radius == 12 and m.contains(0, 0) and not m.contains(11, 0)
    assert m.contains(11, 0, margin=2)
    for name, box in (("Iron", [0, 0, 1, 1]), ("", [0, 0, 1, 1]), ("a b", [0, 0, 1, 1]),
                      ("x" * 33, [0, 0, 1, 1]), ("ok", [0, 0, 0, 1]), ("ok", [0, 0, 1]),
                      ("ok", [0, 0, 300, 10]), ("ok", {"x1": 0}), ("ok", [0, 0, True, 1])):
        with pytest.raises(M.ModuleError):
            M.make(name, box)
    with pytest.raises(M.ModuleError):
        M.make("ok", [0, 0, 1, 1], makes="iron-plate")
    assert M.make("ok", [0, 0, 1, 1], takes=["a", "a"]).takes == ("a",)


def test_load_save_put_and_overlaps(tmp_path):
    path = tmp_path / "lineage" / "modules.json"
    assert M.load(path) == []
    mods, replaced = M.put([], IRON)
    mods, _ = M.put(mods, GEARS)
    assert not replaced
    M.save(path, mods)
    assert M.load(path) == [IRON, GEARS]
    moved = M.make("iron", [0, 0, 50, 30])
    mods, replaced = M.put(mods, moved)
    assert replaced and [m.name for m in mods] == ["iron", "gears"] and mods[0] == moved
    assert M.overlaps(mods + [INNER], INNER) == ["iron"]
    path.write_text("{not json")
    assert M.load(path) == []
    path.write_text(json.dumps({"modules": [IRON.to_dict(), {"name": "BAD", "box": [0]}]}))
    assert M.load(path) == [IRON]  # a bad entry is skipped, not fatal
    with pytest.raises(M.ModuleError):
        M.put([M.make(f"m{i}", [i, 0, i + 1, 1]) for i in range(M.MAX_MODULES)], IRON)


# ------------------------------------------------------------------ routing

def test_a_position_goes_to_the_smallest_box_holding_it():
    mods = [IRON, GEARS, INNER]
    assert M.module_at(mods, 5, 5) == IRON
    assert M.module_at(mods, 15, 15) == INNER
    assert M.module_at(mods, 120, 20) == GEARS
    assert M.module_at(mods, -50, 0) is None


def test_events_are_routed_by_their_positions():
    mods = [IRON, GEARS]
    short = {"event": "supply_short", "item": "iron-plate", "at": {"x": 5, "y": 5}}
    assert M.split(mods, short) == [("iron", short)]
    contaminated = {"event": "belt_contaminated", "item": "coal", "line_at": {"x": 110, "y": 5}}
    assert M.split(mods, contaminated) == [("gears", contaminated)]
    nowhere = {"event": "supply_short", "item": "x", "at": {"x": -500, "y": 0}}
    assert M.split(mods, nowhere) == [(None, nowhere)]
    assert M.split(mods, {"event": "supply_short", "item": "x"}) == [
        (None, {"event": "supply_short", "item": "x"})]
    assert M.split([], short) == [(None, short)]


def test_an_event_with_groups_in_several_modules_is_split():
    down = {"event": "machines_down", "count": 9, "oldest_minutes": 4, "more_groups": 1,
            "groups": [{"reason": "no_fuel", "name": "stone-furnace", "count": 4,
                        "example": {"x": 5, "y": 5}, "places": [{"x": 0, "y": 0, "count": 4}]},
                       {"reason": "no_power", "name": "assembling-machine-1", "count": 3,
                        "example": {"x": 120, "y": 10}},
                       {"reason": "no_fuel", "name": "boiler", "count": 2,
                        "example": {"x": -300, "y": 10}}]}
    parts = dict(M.split([IRON, GEARS], down))
    assert set(parts) == {"iron", "gears", None}
    assert parts["iron"]["count"] == 4 and parts["iron"]["groups"][0]["name"] == "stone-furnace"
    assert parts["gears"]["count"] == 3 and parts[None]["count"] == 2
    assert "more_groups" not in parts["iron"] and parts["iron"]["oldest_minutes"] == 4
    one = {"event": "machines_down", "count": 4, "groups": down["groups"][:1]}
    assert M.split([IRON, GEARS], one) == [("iron", one)]  # all in one: the event unchanged
    stuck = {"event": "train_stuck", "count": 2,
             "trains": [{"id": 1, "position": {"x": 1, "y": 1}},
                        {"id": 2, "position": {"x": 101, "y": 1}}]}
    assert {k: [t["id"] for t in e["trains"]] for k, e in M.split([IRON, GEARS], stuck)} == {
        "iron": [1], "gears": [2]}


def test_positions_in_a_task_text_pick_a_module():
    assert M.text_positions("belt at (12, -40.5) and x=3, y=4") == [(12, -40.5), (3, 4)]
    mods = [IRON, GEARS]
    assert M.module_for_text(mods, "refuel furnaces at (5, 5) and (30, 20)") == IRON
    assert M.module_for_text(mods, "from (5, 5) to (120, 5)") is None  # two modules
    assert M.module_for_text(mods, "at (-500, 5)") is None
    assert M.module_for_text(mods, "keep iron flowing") is None
    assert M.near(IRON, "the chest at (45, 10)") is True  # within NEAR_TILES
    assert M.near(IRON, "the chest at (400, 10)") is False
    assert M.near(IRON, "inserters face the machine") is None
    assert M.slot("supply", "iron") == "supply/iron" and M.unslot("supply/iron") == (
        "supply", "iron")
    assert M.slot("power", None) == "power" and M.unslot("power") == ("power", None)


# ------------------------------------------------------------------ the watch: a slot per module

def test_each_module_has_its_own_slot_and_cool_down():
    now = [1000.0]
    w = areas.AreaWatch(("power", "supply"), cooldown_s=60, clock=lambda: now[0],
                        modules=lambda: [IRON, GEARS])
    a = {"event": "supply_short", "item": "iron-ore", "at": {"x": 5, "y": 5}}
    b = {"event": "supply_short", "item": "iron-plate", "at": {"x": 110, "y": 5}}
    c = {"event": "supply_short", "item": "coal", "at": {"x": -300, "y": 5}}
    w.add({"events": [a, b, c]})
    assert set(w.pending) == {"supply/iron", "supply/gears", "supply"}
    assert w.due() == "supply"  # the whole-map slot first, then the modules
    assert w.take("supply") == c
    w.ended("supply")
    assert w.due() == "supply/iron" and w.take("supply/iron") == a
    w.ended("supply/iron", "blocked", "BLOCKED needs a new line")
    assert w.due() == "supply/gears"  # module iron cooling down does not hold gears back
    w.add({"events": [a]})
    assert "supply/iron" not in w.pending  # quiet: the planner gets it
    quiet = w.take_for_planner()
    assert quiet[0]["module"] == "iron" and "module iron" in quiet[0]["note"]
    w.handed_over("supply/gears")  # another module's handover keeps iron quiet
    assert ("supply/iron", "supply_short", "iron-ore") in w.quiet
    w.handed_over("supply")  # the whole area: every module's quiet ends
    assert not w.quiet


def test_without_modules_the_watch_is_as_before():
    w = areas.AreaWatch(("supply",), cooldown_s=0, modules=lambda: [])
    w.add({"events": [{"event": "supply_short", "item": "x", "at": {"x": 5, "y": 5}}]})
    assert w.due() == "supply"
    broken = areas.AreaWatch(("supply",), cooldown_s=0, modules=lambda: 1 / 0)
    broken.add({"events": [{"event": "supply_short", "item": "x"}]})
    assert broken.due() == "supply"


# ------------------------------------------------------------------ the planner's tool

async def test_the_modules_tool_is_the_planners_with_supply_on(game, run, spec, tools):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    planner = build_server(game, run, spec, delegation=d)
    listed = {t.name: t for t in await planner.list_tools()}
    assert "modules" in listed and "module" in listed["specialist"].input_schema["properties"]
    assert listed["modules"].input_schema == {"type": "object"}  # second tier: one line
    assert len(listed["modules"].description) <= 180
    assert "modules" not in {t.name for t in await tools.list_tools()}  # no specialists
    spec.specialists = ("power",)
    no_supply = build_server(game, run, spec, delegation=d)
    assert "modules" not in {t.name for t in await no_supply.list_tools()}
    sub = build_server(game, run, areas_spec(spec), role="specialist", delegation=d,
                       area="supply")
    assert "modules" not in {t.name for t in await sub.list_tools()}


def areas_spec(spec):
    spec.specialists = areas.AREAS
    return spec


async def test_modules_add_list_replace_delete(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, delegation=d)
    assert (await s.dispatch("modules", {}))["modules"] == []
    r = await s.dispatch("modules", {"name": "iron", "box": [0, 0, 40, 30],
                                     "makes": ["iron-plate"]})
    assert r["status"] == "ok" and not r["replaced"] and r["module"]["box"]["x2"] == 40
    r = await s.dispatch("modules", {"name": "inner", "box": [10, 10, 20, 20]})
    assert r["overlaps"] == ["iron"]
    r = await s.dispatch("modules", {"name": "iron", "box": [0, 0, 50, 30]})
    assert r["replaced"] and M.find(M.load(run.modules_path), "iron").x2 == 50
    listed = (await s.dispatch("modules", {}))["modules"]
    assert [m["name"] for m in listed] == ["iron", "inner"]
    for bad in ({"name": "Bad", "box": [0, 0, 1, 1]}, {"name": "x", "box": [0, 0, 999, 1]},
                {"name": "x"}, {"box": [0, 0, 1, 1]}, {"name": "nope", "delete": True}):
        r = await s.dispatch("modules", bad)
        assert r["status"] == "error" and r["reason"] == "bad_args", bad
    r = await s.dispatch("modules", {"name": "inner", "delete": True})
    assert r["deleted"] == "inner" and [m.name for m in M.load(run.modules_path)] == ["iron"]
    ops = [(e["op"], e["name"]) for e in kinds(run, "modules")]
    assert ops[0] == ("set", "iron") and ops[-1] == ("delete", "inner")


async def test_a_supply_task_goes_to_its_module(game, run, spec):
    M.save(run.modules_path, [IRON, GEARS])
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, delegation=d)
    assert s._task_module("supply", "gears", "anything") == GEARS
    assert s._task_module("supply", None, "furnaces at (5, 5) starve") == IRON
    assert s._task_module("supply", None, "furnaces starve") is None
    assert s._task_module("power", None, "boilers at (5, 5)") is None  # only supply
    for args in ({"area": "supply", "task": "x", "module": "nope"},
                 {"area": "power", "task": "x", "module": "iron"}):
        r = await s.dispatch("specialist", args)
        assert r["status"] == "error" and r["reason"] == "bad_args", args
    r = await s.dispatch("specialist", {"area": "supply", "task": "x", "module": "nope"})
    assert "iron, gears" in r["detail"]


# ------------------------------------------------------------------ a module's session

def test_the_brief_holds_the_module():
    b = areas.brief_text("supply", "fix it", "done", 50, "", module=IRON)
    assert "Module: iron, box x 0..40, y 0..30; makes iron-plate; takes iron-ore." in b
    assert "Your module notes" in b and "inside this box" in b
    plain = areas.brief_text("supply", "fix it", "done", 50, "")
    assert "Module" not in plain and "Your area notes" in plain


async def test_a_module_sessions_notes_and_reads(game, run, spec, fake_game, live_run,
                                                 monkeypatch):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, role="specialist", delegation=d, area="supply",
                     module=IRON)
    listed = {t.name: t for t in await s.list_tools()}
    for name in ("area_status", "bottlenecks"):
        assert "x1" not in (s._full[name][1].get("required") or []), name
        assert "x1" not in (listed[name].input_schema.get("required") or []), name
    r = await s.dispatch("area_notes", {"text": "furnaces at (5, 5)"})
    assert r["module"] == "iron" and run.area_notes_read("supply", "iron") == "furnaces at (5, 5)"
    assert run.area_notes_read("supply") == ""
    assert run.area_notes_path("supply", "iron").parts[-3:] == ("areas", "supply", "iron.md")
    areas_read = []
    real = game.area_status

    async def area_status(area):
        areas_read.append(dict(area))
        return await real(area)
    monkeypatch.setattr(game, "area_status", area_status)
    r = await s.dispatch("area_status", {})
    assert r["status"] == "ok" and r["read"] == "module iron's box"
    assert areas_read[-1] == {"x1": 0, "y1": 0, "x2": 40, "y2": 30}
    r = await s.dispatch("area_status", {"x1": 100, "y1": 0, "x2": 110, "y2": 5})
    assert areas_read[-1]["x1"] == 100 and "read" not in r  # explicit coordinates are kept
    await s.dispatch("supply", {})
    assert {k: fake_game.supply_calls[-1][k] for k in IRON.box} == IRON.box
    await s.dispatch("trace", {"item": "iron-plate"})
    assert fake_game.trace_calls[-1] == {"item": "iron-plate", "x": 20, "y": 15}
    seen = []

    async def scan(radius, types, extra):
        seen.append((radius, dict(extra or {})))
        return {"status": "ok", "entities": {}, "tick": 1}
    monkeypatch.setattr(game, "scan", scan)
    r = await s.dispatch("scan", {})
    assert seen[-1] == (25, {"x": 20, "y": 15}) and "around module iron" in r["read"]
    await s.dispatch("scan", {"radius": 5})
    assert seen[-1] == (5, {"x": 20, "y": 15})
    await s.dispatch("scan", {"x": 1, "y": 2})
    assert seen[-1] == (32, {"x": 1, "y": 2})


async def test_a_whole_map_session_reads_as_before(game, run, spec, fake_game, live_run):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, role="specialist", delegation=d, area="supply")
    r = await s.dispatch("area_status", {})
    assert r["status"] == "ok" and "read" not in r  # the whole factory's overview
    await s.dispatch("supply", {})
    assert not set(fake_game.supply_calls[-1]) & {"x1", "y1"}


def test_a_module_session_reads_the_lessons_of_its_place(tmp_path):
    adj = tmp_path / "adjustments.jsonl"
    for text in ("Inserters drop on the far lane of a belt.",
                 "The chest at (30, 20) holds the coal for the furnaces.",
                 "The belt at (500, 500) side-loads copper onto the iron lane."):
        lessons.append(adj, text, {"tool": "scan", "result_quote": "seen"})
    whole = lessons.prompt_section(None, adj, "supply")
    assert "(500, 500)" in whole and "(30, 20)" in whole
    mine = lessons.prompt_section(None, adj, "supply", module=IRON)
    assert "(30, 20)" in mine and "far lane" in mine and "(500, 500)" not in mine
    assert "1 lessons about other parts of the map" in mine


def test_the_overview_names_groups_after_the_planners_modules():
    from autopilot import overview
    group = {"label": "iron-plate", "machines": {"stone-furnace": 8}, "x1": 12, "y1": 4,
             "x2": 18, "y2": 20}
    plan = {"name": "smelter_v1", "area": 400, "keys": {("stone-furnace", None)},
            "box": (0, 0, 20, 20)}
    assert overview.plan_of(group, [plan], "recipe") is None  # no recipe key: as before
    assert overview.plan_of(group, overview.region_boxes([IRON, INNER]) + [plan],
                            "recipe") == "inner"  # the smallest box holding its centre
    away = {**group, "x1": 500, "x2": 510}
    assert overview.plan_of(away, overview.region_boxes([IRON]), "recipe") is None


def test_the_planner_prompt_names_modules_only_with_supply():
    on = launcher.render_system_prompt("x", specialists=("power", "supply"))
    assert "`modules`" in on
    assert "`modules`" not in launcher.render_system_prompt("x", specialists=("power",))
    assert "module" in launcher.render_specialist_prompt("supply")


# ------------------------------------------------------------------ end to end (fake claude)

async def test_the_planner_registers_a_module_and_hands_it_a_task(daemon, fake_game,
                                                                  fake_claude, spec):
    fake_claude.set(steps=[
        {"call": "modules", "args": {"name": "iron", "box": [0, 0, 40, 30],
                                     "makes": ["iron-plate"]}},
        {"call": "specialist", "args": {"area": "supply",
                                        "task": "the furnaces at (5, 5) starve of coal"}}],
        result=DONE)
    fake_claude.set_executor(steps=[{"call": "area_status"},
                                    {"call": "area_notes", "args": {"text": "coal chest (3, 3)"}}],
                             result="DONE coal belt fixed")
    run = await play(daemon, fake_game, spec)
    r = planner_results(fake_claude)[1]
    assert r["area"] == "supply" and r["module"] == "iron" and r["status"] == "done"
    launch = fake_claude.launches("specialist:supply")[0]["argv"]
    brief = launch[launch.index("-p") + 1]
    assert "Module: iron, box x 0..40, y 0..30" in brief and "Your module notes" in brief
    assert run.area_notes_read("supply", "iron") == "coal chest (3, 3)"
    assert run.area_notes_read("supply") == ""
    calls = [c for c in kinds(run, "tool_call") if c.get("agent") == "specialist:supply"]
    assert calls and all(c.get("module") == "iron" for c in calls)
    ends = [e for e in kinds(run, "delegation") if e["stage"] == "end"]
    assert ends[-1]["module"] == "iron"


async def test_an_alert_in_a_module_wakes_that_modules_session(daemon, fake_game, fake_claude,
                                                               spec):
    down = {"event": "machines_down", "count": 4, "oldest_minutes": 3,
            "groups": [{"reason": "no_fuel", "name": "stone-furnace", "count": 4,
                        "example": {"x": 5, "y": 5}}]}
    fake_game.game_events.append(down)
    fake_claude.set(steps=[
        {"call": "modules", "args": {"name": "iron", "box": [0, 0, 40, 30]}},
        {"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "area_status"}], result="DONE refuelled")
    run = await play(daemon, fake_game, spec)
    woke = [r["specialist"] for r in planner_results(fake_claude) if "specialist" in r]
    assert len(woke) == 1 and woke[0]["module"] == "iron" and woke[0]["status"] == "done"
    launch = fake_claude.launches("specialist:supply")[0]["argv"]
    brief = launch[launch.index("-p") + 1]
    assert "Module: iron" in brief and "machines_down" in brief
    alert = kinds(run, "specialist_alert")
    assert alert and alert[0]["module"] == "iron"


# ------------------------------------------------------------------ surfaces

VULCAN = M.make("tungsten", [0, 0, 40, 30], surface="vulcanus")


def test_a_module_lies_on_one_surface_and_old_stores_are_nauvis(tmp_path):
    assert IRON.surface == "nauvis" and "surface" not in IRON.to_dict()
    assert VULCAN.to_dict()["surface"] == "vulcanus" and "on vulcanus" in VULCAN.brief()
    path = tmp_path / "modules.json"
    path.write_text(json.dumps({"modules": [{"name": "old", "box": {"x1": 0, "y1": 0,
                                                                     "x2": 5, "y2": 5}}]}))
    [old] = M.load(path)
    assert old.surface == "nauvis"
    M.save(path, [old, VULCAN])
    assert [m.surface for m in M.load(path)] == ["nauvis", "vulcanus"]
    assert M.overlaps([IRON, VULCAN], VULCAN) == []  # the same box on another surface
    with pytest.raises(M.ModuleError):
        M.make("x", [0, 0, 1, 1], surface=3)


def test_events_go_to_the_modules_of_their_own_surface():
    mods = [IRON, VULCAN]
    here = {"event": "supply_short", "item": "x", "at": {"x": 5, "y": 5}}
    assert M.split(mods, here) == [("iron", here)]  # no surface: Nauvis
    there = {**here, "surface": "vulcanus"}
    assert M.split(mods, there) == [("tungsten", there)]
    space = {**here, "surface": "platform-1"}
    assert M.split(mods, space) == [(None, space)]
    assert M.module_at(mods, 5, 5, "vulcanus") is VULCAN
    assert M.module_at(mods, 5, 5, "nauvis") is IRON
    w = areas.AreaWatch(("supply",), cooldown_s=0, modules=lambda: mods)
    w.add({"events": [there]})
    assert set(w.pending) == {"supply/tungsten"}


async def test_the_modules_tool_takes_a_surface_and_keeps_it_on_replace(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, delegation=d)
    r = await s.dispatch("modules", {"name": "w", "box": [0, 0, 10, 10], "surface": "vulcanus"})
    assert r["module"]["surface"] == "vulcanus"
    r = await s.dispatch("modules", {"name": "w", "box": [0, 0, 20, 10]})
    assert r["module"]["surface"] == "vulcanus"
    r = await s.dispatch("modules", {"name": "n", "box": [0, 0, 10, 10]})
    assert "surface" not in r["module"]  # yours: the fake character is on Nauvis


def test_a_module_off_nauvis_reads_the_lessons_of_its_planet():
    from pathlib import Path
    import tempfile
    adj = Path(tempfile.mkdtemp()) / "adjustments.jsonl"
    for text in ("The chest at (30, 20) holds the coal for the furnaces.",
                 "On vulcanus the belt at (10, 10) carries tungsten ore.",
                 "Inserters drop on the far lane of a belt."):
        lessons.append(adj, text, {"tool": "scan", "result_quote": "seen"})
    there = lessons.prompt_section(None, adj, "supply", module=VULCAN)
    assert "(10, 10)" in there and "far lane" in there and "(30, 20)" not in there
    home = lessons.prompt_section(None, adj, "supply", module=IRON)
    assert "(30, 20)" in home and "(10, 10)" not in home


def test_the_overview_names_only_the_plans_of_its_surface():
    from autopilot import overview
    recs = [{"name": "a", "plan": {"entities": [{"name": "x", "x": 1, "y": 1}]}},
            {"name": "b", "surface": "vulcanus",
             "plan": {"entities": [{"name": "x", "x": 1, "y": 1}]}}]
    assert [p["name"] for p in overview.plan_boxes(recs)] == ["a", "b"]
    assert [p["name"] for p in overview.plan_boxes(recs, "nauvis")] == ["a"]
    assert [p["name"] for p in overview.plan_boxes(recs, "vulcanus")] == ["b"]


async def test_the_overview_picks_the_modules_of_the_surface_it_read(game, run, spec,
                                                                     fake_game, live_run):
    M.save(run.modules_path, [IRON, VULCAN])
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    s = build_server(game, run, spec, delegation=d)
    group = {"label": "iron-plate", "machines": {"stone-furnace": 8}, "count": 8,
             "x1": 12, "y1": 4, "x2": 18, "y2": 20, "working_pct": 10}

    async def ov(args):
        return {"groups": [group], "groups_total": 1, "swept": True, "surface": "vulcanus"}
    s.game.overview = ov
    r = await s.dispatch("area_status", {})
    assert r["modules"][0].startswith("tungsten "), r


async def test_a_plan_built_off_nauvis_keeps_its_surface(tools):
    srv = tools.server
    store = srv._store()
    store.save("smelt", {"plan": {"entities": [{"name": "x", "x": 1, "y": 1}]}})
    srv._stamp_surface("smelt", {"surface": "vulcanus"})
    assert store.load("smelt")["surface"] == "vulcanus"
    srv._stamp_surface("smelt", {})
    assert store.load("smelt")["surface"] == "nauvis"


# ------------------------------------------------------------------ batching and back-off

def test_due_slots_of_an_area_batch_and_end_together():
    now = [1000.0]
    w = areas.AreaWatch(("supply",), cooldown_s=60, clock=lambda: now[0],
                        modules=lambda: [IRON, GEARS])
    a = {"event": "supply_short", "item": "iron-ore", "at": {"x": 5, "y": 5}}
    b = {"event": "supply_short", "item": "iron-plate", "at": {"x": 110, "y": 5}}
    w.add({"events": [a, b]})
    first = w.due()
    assert w.due_more("supply", first, 3) == [s for s in ("supply/gears", "supply/iron")
                                              if s != first]
    other = w.due_more("supply", first, 3)[0]
    w.take(first), w.take(other)
    w.batch("supply", [first, other])
    w.ended("supply", "blocked", "BLOCKED both need new lines")
    assert not w.current and {first, other} <= set(w.last_end)
    assert all(k[0] in (first, other) for k in w.quiet) and len(w.quiet) == 2
    assert w.wake_counts()["wakes_last_hour"] == {first: 1, other: 1}


def test_a_key_that_keeps_coming_back_backs_off():
    now = [0.0]
    w = areas.AreaWatch(("power",), cooldown_s=180, clock=lambda: now[0])
    key = areas.alert_key("power", POWER_EV)
    gaps = []
    for _ in range(5):
        w.add({"events": [POWER_EV]})
        t0 = now[0]
        while w.due() is None:
            now[0] += 10
        gaps.append(now[0] - t0)
        w.take("power")
        w.ended("power", "done")
    assert gaps[0] == 0 and gaps[1] == 180 and gaps[2] == 360 and gaps[3] == 720
    assert gaps[4] == areas.BACKOFF_MAX_S
    now[0] += areas.BACKOFF_RESET_S + 1                 # quiet for long: forgotten
    assert w.backoff(key, now[0]) == 0


POWER_EV = {"event": "power_low", "network": 1}


def test_the_batched_task_lists_each_alert_with_its_module():
    a = {"event": "supply_short", "item": "iron-ore"}
    text = areas.batch_text([(IRON, a, ""), (None, {"event": "machines_down"}, "x" * 5000)])
    assert text.startswith("2 supply alerts at once")
    assert "1. Module: iron" in text and "2. Outside every module." in text
    assert len(text) < 2500


async def test_alerts_of_two_modules_wake_one_session(daemon, fake_game, fake_claude, spec):
    downs = [{"event": "machines_down", "count": 4, "oldest_minutes": 3,
              "groups": [{"reason": "no_fuel", "name": "stone-furnace", "count": 4,
                          "example": {"x": x, "y": 5}}]} for x in (5, 110)]
    fake_game.game_events.extend(downs)
    fake_claude.set(steps=[
        {"call": "modules", "args": {"name": "iron", "box": [0, 0, 40, 30]}},
        {"call": "modules", "args": {"name": "gears", "box": [100, 0, 140, 40]}},
        {"call": "observe_self"}, {"call": "observe_self"}], result=DONE)
    fake_claude.set_executor(steps=[{"call": "area_status"}], result="DONE refuelled both")
    run = await play(daemon, fake_game, spec)
    launches = fake_claude.launches("specialist:supply")
    assert len(launches) == 1
    brief = launches[0]["argv"][launches[0]["argv"].index("-p") + 1]
    # (the events came with the first call, before module gears was named: the whole map's)
    assert "2 supply alerts at once" in brief and "Module: iron" in brief \
        and "Outside every module" in brief
    [alert] = kinds(run, "specialist_alert")
    assert sorted(alert["batch"]) == ["supply", "supply/iron"]
    assert alert["wakes_last_hour"] == {"supply": 1, "supply/iron": 1}
