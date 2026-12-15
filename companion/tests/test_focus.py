"""Focus and sweep (focus.py, sweep.py): the focus store and checks, alert routing by place,
reads that default to the focus, the overview split, off-focus counts of a delegation, the
sweep's diff and `recurring`, and the `focus` tool."""
import json
from collections import Counter
from types import SimpleNamespace

import pytest

from autopilot import areas, focus as focus_mod, news, overview, sweep as sweep_mod
from autopilot.areas import AreaWatch
from autopilot.delegate import Delegation, ExecutorSession
from autopilot.planning.gamedata import GameData
from autopilot.tools import build_server
from fake_game import SNAPSHOT
from test_areas import spec  # noqa: F401 - the fixture

GD = GameData.load(SNAPSHOT)
F = focus_mod.Focus(0, 0, 80, "nauvis", "green circuits", "green circuits at 2/s")


def group(label="electronic-circuit", count=4, pct=50, x=40, y=-20, **kw):
    return {"label": label, "machines": kw.pop("machines", {"assembling-machine-2": count}),
            "count": count, "x1": x, "y1": y, "x2": x + 9, "y2": y + 3, "working_pct": pct,
            "sampled": count, **kw}


# ------------------------------------------------------------------ the focus itself

def test_make_checks_and_defaults(tmp_path):
    f = focus_mod.make(10, -20.25, None, None, " make  gears ", "gears at 5/s", 600)
    assert (f.x, f.y, f.radius, f.surface, f.purpose) == (10, -20.2, 80, "nauvis", "make gears")
    for bad in [dict(x=None), dict(radius=500), dict(radius=2), dict(purpose=""),
                dict(done_when="x" * 300), dict(surface=5)]:
        a = {"x": 1, "y": 1, "radius": None, "surface": None, "purpose": "p",
             "done_when": "d", **bad}
        with pytest.raises(focus_mod.FocusError):
            focus_mod.make(**a)
    p = tmp_path / "focus.json"
    focus_mod.save(p, f)
    assert focus_mod.load(p) == f
    focus_mod.save(p, None)
    assert focus_mod.load(p) is None and not p.exists()
    focus_mod.save(p, None)  # clearing twice is fine
    p.write_text("{not json")
    assert focus_mod.load(p) is None


def test_urgent_events():
    for kind in ("attacked", "destroyed", "power_short", "power_low", "research_finished",
                 "defences_low", "defence_outgunned", "evolution_tier",
                 "nest_absorbing_pollution", "enemy_base_near", "pollution_at_spawner",
                 "pollution_near_spawners", "defence_review"):
        assert focus_mod.is_urgent({"event": kind})  # defence first: none waits for the sweep
    low = {"event": "resources_low", "minutes_left": 25, "drills": 8}
    assert not focus_mod.is_urgent(low)
    assert focus_mod.is_urgent({**low, "minutes_left": 9})
    assert not focus_mod.is_urgent({**low, "dry_drills": 2})  # stage 1
    assert focus_mod.is_urgent({**low, "dry_drills": 4})      # stage 2: half dry
    for kind in ("supply_short", "machines_down", "belt_contaminated"):
        assert not focus_mod.is_urgent({"event": kind})


def test_split_event_by_place():
    near = {"event": "supply_short", "item": "iron-plate", "at": {"x": 50, "y": 50}}
    far = {**near, "at": {"x": 400, "y": 0}}
    assert focus_mod.split_event(F, near) == (near, None)
    assert focus_mod.split_event(F, far) == (None, far)
    assert focus_mod.split_event(None, far) == (far, None)  # no focus: as before
    margin = {**near, "at": {"x": 80 + focus_mod.MARGIN - 1, "y": 0}}
    assert focus_mod.split_event(F, margin)[1] is None
    blind = {"event": "supply_short", "item": "x"}  # no position: never held
    assert focus_mod.split_event(F, blind) == (blind, None)
    other = {**near, "surface": "vulcanus"}
    assert focus_mod.split_event(F, other) == (None, other)
    hit = {"event": "attacked", "position": {"x": 900, "y": 900}}
    assert focus_mod.split_event(F, hit) == (hit, None)  # urgent: wherever it is
    down = {"event": "machines_down", "count": 5, "groups": [
        {"reason": "no_fuel", "count": 3, "places": [{"x": 10, "y": 10}]},
        {"reason": "no_power", "count": 2, "example": {"x": 500, "y": 500}}]}
    keep, held = focus_mod.split_event(F, down)
    assert [g["reason"] for g in keep["groups"]] == ["no_fuel"] and keep["count"] == 1
    assert [g["reason"] for g in held["groups"]] == ["no_power"]
    turrets = {"event": "defences_low", "groups": [{"place": {"x": 600, "y": 0}}]}
    assert focus_mod.split_event(F, turrets) == (turrets, None)  # urgent: ammo out far away
    nest = {"event": "enemy_base_near", "bases": [{"place": {"x": 600, "y": 0}}]}
    assert focus_mod.split_event(F, nest) == (nest, None)  # defence first
    absorbing = {"event": "nest_absorbing_pollution", "nests": [{"place": {"x": 600, "y": 0}}]}
    assert focus_mod.split_event(F, absorbing) == (absorbing, None)
    belts = {"event": "construction_stalled", "groups": [{"place": {"x": 600, "y": 0}}]}
    assert focus_mod.split_event(F, belts) == (None, belts)


def test_off_focus_calls():
    assert focus_mod.off_focus(F, "walk_to", {"x": 10, "y": 10}) is False
    assert focus_mod.off_focus(F, "walk_to", {"x": 300, "y": 10}) is True
    assert focus_mod.off_focus(F, "insert", {"unit_number": 5}) is None  # no position
    assert focus_mod.off_focus(None, "walk_to", {"x": 300, "y": 10}) is None
    assert focus_mod.off_focus(F, "area_status", {"x1": 200, "y1": 0, "x2": 260, "y2": 40})
    assert focus_mod.off_focus(F, "route", {"start": {"x": 0, "y": 0},
                                            "goal": {"x": 0, "y": 500}}) is True
    steps = {"steps": [{"tool": "walk_to", "args": {"x": 1, "y": 1}},
                       {"tool": "take", "args": {"unit_number": 3}},
                       {"tool": "place", "args": {"item": "x", "x": 250, "y": 0}}]}
    assert focus_mod.off_focus(F, "do", steps) is True
    assert focus_mod.off_focus(F, "scan", {"x": 1, "y": 1, "surface": "vulcanus"}) is True


# ------------------------------------------------------------------ alerts held outside it

SHORT_FAR = {"event": "supply_short", "item": "copper-plate", "machines": 6,
             "at": {"x": 400, "y": 400}}
SHORT_NEAR = {**SHORT_FAR, "item": "iron-plate", "at": {"x": 20, "y": 20}}
POWER = {"event": "power_short", "network": 3, "position": {"x": 900, "y": 900}}


def test_the_watch_holds_alerts_outside_the_focus():
    held = []
    w = AreaWatch(("power", "supply"), focus=lambda: F, on_hold=held.append)
    w.add({"events": [SHORT_FAR, SHORT_NEAR, POWER]})
    assert set(w.pending) == {"supply", "power"}
    assert w.pending["supply"]["item"] == "iron-plate"
    assert held == [SHORT_FAR] and w.held == 1
    plain = AreaWatch(("power", "supply"))  # no focus: as before
    plain.add({"events": [SHORT_NEAR, SHORT_FAR]})
    assert plain.pending["supply"]["item"] == "copper-plate"
    off = AreaWatch(("supply",), focus=lambda: None)
    off.add({"events": [SHORT_FAR]})
    assert off.pending["supply"] == SHORT_FAR


def test_the_digest_keeps_held_alerts_and_the_defence_tally():
    d = news.Digest()
    d.hold({**SHORT_FAR, "places": [1, 2]})
    d.count([{"event": "attacked", "name": "gun-turret"},
             {"event": "destroyed", "name": "gun-turret"},
             {"event": "destroyed", "name": "character"},
             {"event": "pollution_at_spawner"}, {"event": "built"}])
    held, tally, destroyed = d.take_sweep()
    assert held == [{"event": "supply_short", "item": "copper-plate"}]
    assert tally == Counter({"destroyed": 2, "attacked": 1, "pollution_at_spawner": 1})
    assert destroyed == Counter({"gun-turret": 1})
    assert d.take_sweep() == ([], Counter(), Counter())


# ------------------------------------------------------------------ the overview split

def test_the_overview_keeps_detail_inside_the_focus_only():
    groups = [group(pct=40, x=10, y=10),
              group(label="iron-gear-wheel", pct=30, x=500, y=0, idle={"no_ingredients": 60},
                    missing={"iron-plate": 9}),
              group(label="copper-cable", pct=99, x=600, y=0),
              group(label="pipe", pct=99, x=700, y=0)]
    r = overview.build({"groups": groups, "groups_total": 4, "swept": True, "surface": "nauvis"},
                       GD, [], focus=F)
    assert len(r["modules"]) == 1 and r["modules"][0].startswith("electronic-circuit x4 @14,12")
    assert r["fine"] == []
    assert r["outside_focus"] == ["iron-gear-wheel @504,2: 30%, no_ingredients (iron-plate)"]
    assert r["outside_fine"] == 2 and "modules_not_listed" not in r
    assert r["focus"].startswith("(0, 0) r80")
    other = overview.build({"groups": groups, "swept": True, "surface": "vulcanus"}, GD, [],
                           focus=F)
    assert "outside_focus" not in other and len(other["modules"]) == 2  # not the focus's surface
    assert overview.build({"groups": groups, "swept": True}, GD, []) == \
        overview.build({"groups": groups, "swept": True}, GD, [], focus=None)


# ------------------------------------------------------------------ the sweep

def _sweep(groups, state, spm=None, held=(), tally=None, destroyed=None, power=None, tick=0):
    return sweep_mod.build(reason="asked", tick=tick, overview_reply={"groups": groups,
                                                                       "swept": True},
                           spm=spm, power=power, held=list(held), tally=tally or Counter(),
                           destroyed=destroyed or Counter(), state=state, gd=GD, focus=F)


def test_a_sweep_reports_changes_and_recurring_problems():
    starved = group(label="iron-gear-wheel", pct=20, x=100, y=0, idle={"no_ingredients": 70},
                    missing={"iron-plate": 9})
    ok = group(pct=95, x=10, y=10)
    drills = group(label="coal", machines={"electric-mining-drill": 8}, count=8, pct=90, x=-200,
                   y=50, ore_minutes=25, down={"no_minable_resources": 2})
    spm = {"full_set": 12.0, "limited_by": "logistic-science-pack"}
    out, state = _sweep([starved, ok], {}, spm=spm)
    assert out["sites"] == ["iron-gear-wheel x4 @104,2: starved 20%, no_ingredients (iron-plate)"]
    assert out["sites_ok"] == "1" and "recurring" not in out
    assert out["science"] == "12 full sets/min, limited by logistic-science-pack"
    assert out["focus"] == "(0, 0) r80: green circuits"
    # 20 minutes later: the gears are still starved, the circuits too now, coal runs low
    bad_ok = {**ok, "working_pct": 40, "idle": {"output_full": 60}}
    power = {"networks": [{"network": 1, "demand_w": 9e6, "production_max_w": 10e6,
                           "satisfaction": 1}, {"network": 2, "demand_w": 1e6,
                                                "production_max_w": 8e6}]}
    out2, state2 = _sweep([starved, bad_ok, drills], state, held=[SHORT_FAR, SHORT_FAR, POWER],
                          spm={"full_set": 9.5, "limited_by": "iron-plate"}, power=power,
                          tally=Counter({"attacked": 3, "destroyed": 1}),
                          destroyed=Counter({"gun-turret": 1}), tick=72000)
    assert out2["since_min"] == 20
    assert "electronic-circuit x4 @14,12: idle 40%, output_full (was working)" in out2["sites"]
    assert "coal mining x8 @-196,52: starved 90%, no_minable_resources 2 (new)" in out2["sites"]
    assert out2["sites_ok"] == "0 (was 1)"
    assert out2["science"] == ("9.5 full sets/min (was 12), limited by iron-plate (was "
                               "logistic-science-pack)")
    assert out2["ore"] == ["coal mining @-196,52: ~25 min left, dry 2/8"]
    assert out2["held_alerts"] == ["supply_short copper-plate x2", "power_short"]
    assert out2["defence"] == "attacked 3; destroyed 1 (gun-turret 1)"
    assert out2["power"] == "network 1: 9.0 of 10.0 MW max (10% headroom)"
    assert "site iron-gear-wheel @104,2: starved in 2 of 2 sweeps" in out2["recurring"]
    assert "item iron-plate: short in 2 of 2 sweeps" in out2["recurring"]
    assert "ask" in out2
    assert len(json.dumps(out2)) < sweep_mod.SIZE_BYTES
    # a third: gears fixed; iron-plate short again is still recurring (2 of 3)
    fixed = {**starved, "working_pct": 99, "idle": {}, "missing": {}}
    out3, state3 = _sweep([fixed, bad_ok], state2, spm={"full_set": 9.5,
                                                       "limited_by": "iron-plate"}, tick=144000)
    assert "iron-gear-wheel @104,2: working (was starved)" in out3["sites"]
    assert "item iron-plate: short in 3 of 3 sweeps" in out3["recurring"]
    assert not any(r.startswith("site iron-gear-wheel") for r in out3["recurring"])
    assert len(state3["history"]) == sweep_mod.RECURRING_WINDOW - 1


def test_a_sweep_stays_small_on_a_big_base():
    groups = [group(label=f"recipe-{i}", pct=10, x=i * 40, idle={"no_ingredients": 90},
                    missing={f"item-{i}": 5, f"other-{i}": 3}) for i in range(60)]
    held = [{"event": "supply_short", "item": f"item-{i}"} for i in range(50)]
    out, state = _sweep(groups, {}, held=held, spm={"full_set": 1, "limited_by": "x"})
    out, _ = _sweep(groups, state, held=held, spm={"full_set": 1, "limited_by": "x"},
                    tick=72000)
    assert len(json.dumps(out)) <= sweep_mod.SIZE_BYTES
    assert out["sites_not_listed"] > 0 and len(out["held_alerts"]) <= sweep_mod.HELD_LINES + 1


def test_sweep_state_and_due(tmp_path):
    p = tmp_path / "sweeps.json"
    assert sweep_mod.load(p) == {}
    sweep_mod.save(p, {"tick": 5})
    assert sweep_mod.load(p) == {"tick": 5}
    assert not sweep_mod.due({"tick": 5}, 5 + sweep_mod.SWEEP_TICKS - 1)
    assert sweep_mod.due({"tick": 5}, 5 + sweep_mod.SWEEP_TICKS)
    assert not sweep_mod.due({}, 10 ** 9)


# ------------------------------------------------------------------ the tool

async def test_focus_tool_sets_shows_and_clears_with_a_sweep(tools, run, fake_game):
    r = await tools.call("focus")
    assert r["focus"] is None and "note" in r
    r = await tools.call("focus", {"x": 10, "y": 20, "purpose": "gears",
                                   "done_when": "gears at 5/s"})
    assert r["status"] == "ok" and r["focus"]["radius"] == 80 and "replaced" not in r
    assert focus_mod.load(run.focus_path).purpose == "gears"
    r = await tools.call("focus")
    assert r["focus"]["x"] == 10 and r["set_minutes_ago"] == 0
    notes = await tools.call("notes_read")
    assert notes["focus"].startswith("(10, 20) r80: gears; done when")
    r = await tools.call("focus", {"x": 1, "y": 1, "radius": 999, "purpose": "p",
                                   "done_when": "d"})
    assert r["reason"] == "bad_args"
    r = await tools.call("focus", {"x": 1, "y": 1, "purpose": "p", "done_when": "d",
                                   "clear": True})
    assert r["reason"] == "bad_args"
    fake_game.spm_reply = {"full_set": 4, "limited_by": "automation-science-pack",
                           "packs": {}}
    r = await tools.call("focus", {"sweep": True})
    assert r["sweep"]["why"] == "asked" and r["sweep"]["focus"].startswith("(10, 20)")
    r = await tools.call("focus", {"clear": True})
    assert r["cleared"].startswith("(10, 20)") and r["sweep"]["why"] == "focus cleared"
    assert r["sweep"]["focus"] == "none"
    assert focus_mod.load(run.focus_path) is None
    r = await tools.call("focus", {"clear": True})
    assert r["reason"] == "bad_args"
    entries = run.timeline.entries()
    ops = [e["op"] for e in entries if e["kind"] == "focus"]
    assert ops == ["set", "clear"]
    sweeps = [e for e in entries if e["kind"] == "sweep"]
    assert [e["why"] for e in sweeps] == ["asked", "focus cleared"]
    assert "since_min" in sweeps[1]["sweep"]


async def test_map_and_scan_default_to_the_focus(tools, run, fake_game):
    await tools.call("map")
    assert "radius" not in fake_game.map_calls[-1]  # no focus: the whole map, as before
    focus_mod.save(run.focus_path, focus_mod.Focus(300, 0, 60, "nauvis", "p", "d"))
    r = await tools.call("map")
    assert {k: fake_game.map_calls[-1].get(k) for k in ("x", "y", "radius")} == \
        {"x": 300, "y": 0, "radius": 60}
    assert "focus circle" in r["read"]
    await tools.call("map", {"radius": 500})
    assert fake_game.map_calls[-1]["radius"] == 500 and "x" not in fake_game.map_calls[-1]
    r = await tools.call("scan")  # the character stands at the origin: outside the focus
    assert "focus centre" in r["read"]
    focus_mod.save(run.focus_path, focus_mod.Focus(0, 0, 60, "nauvis", "p", "d"))
    r = await tools.call("scan")  # inside: around the character, as before
    assert "read" not in r


async def test_the_periodic_sweep_comes_with_a_result(tools, run, fake_game):
    await tools.call("observe_self")
    assert not run.sweeps_path.exists()  # no focus ever: nothing
    await tools.call("focus", {"x": 0, "y": 0, "purpose": "p", "done_when": "d"})
    r = await tools.call("observe_self")
    assert "sweep" not in r
    fake_game.tick += sweep_mod.SWEEP_TICKS
    r = await tools.call("research")
    assert r["sweep"]["why"] == "20 game minutes"
    r = await tools.call("research")
    assert "sweep" not in r


async def test_a_far_resources_low_waits_for_the_sweep(tools, run, fake_game):
    tools.server.game.observation_events = True
    focus_mod.save(run.focus_path, F)
    far = {"event": "resources_low", "resource": "coal", "drills": 8, "minutes_left": 25,
           "position": {"x": 500, "y": 500}}
    fake_game.game_events.append(dict(far))
    r = await tools.call("observe_self")
    assert not [e for e in (r.get("game_events") or {}).get("events") or []
                if e.get("event") == "resources_low"]
    fake_game.game_events.append({**far, "minutes_left": 8})  # urgent: wherever it is
    r = await tools.call("observe_self")
    assert [e["event"] for e in r["game_events"]["events"]] == ["resources_low"]
    s = await tools.call("focus", {"sweep": True})
    assert s["sweep"]["held_alerts"] == ["resources_low coal"]


# ------------------------------------------------------------------ delegation

class _Proc:
    def __init__(self, report):
        self.info = SimpleNamespace(last_result=report, code=0)

    async def wait(self):
        return self.info

    async def kill(self):
        return self.info


async def test_a_delegation_carries_the_focus_and_counts_off_focus_calls(game, run, spec,
                                                                          live_run):
    briefs = []

    async def starter(d, brief):
        briefs.append(brief)
        # the executor's calls, as its server reports them
        d.after_call("walk_to", {"status": "finished"}, {"x": 5, "y": 5})
        d.after_call("take", {"status": "finished"}, {"unit_number": 9})
        d.after_call("walk_to", {"status": "finished"}, {"x": 900, "y": 5})
        return ExecutorSession(process=_Proc("DONE fetched"), stop=_noop)

    d = Delegation(timeline=run.timeline, game=game, starter=starter)
    server = build_server(game, run, spec, delegation=d)
    focus_mod.save(run.focus_path, F)
    r = await d.start("fetch plates", "plates in the chest", 30, None)
    assert "Focus: green circuits, around (0, 0) r80" in briefs[0]
    assert r["status"] == "done" and r["off_focus_calls"] == 1
    end = [e for e in run.timeline.entries() if e["kind"] == "delegation"
           and e["stage"] == "end"][-1]
    assert end["off_focus_calls"] == 1 and end["positional_calls"] == 2
    await d.start("what is short?", "answered", 5, None, look=True)
    assert "Focus" not in briefs[1]  # a look's question may be about anywhere
    focus_mod.save(run.focus_path, None)
    r = await d.start("fetch plates", "plates in the chest", 30, None)
    assert "Focus" not in briefs[2] and "off_focus_calls" not in r  # no focus: as before
    assert server.watch.focus is not None and server.watch.on_hold is not None


async def _noop():
    return None


def test_held_alerts_are_documented_as_the_urgent_set():
    assert set(focus_mod.URGENT_EVENTS) <= {e for v in areas.TRIGGERS.values() for e in v}
    for e in focus_mod.URGENT_EVENTS:
        assert e in focus_mod.__doc__
