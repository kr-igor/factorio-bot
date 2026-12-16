"""The defence rating and defence first: `enemies {defence}`, its alerts' area and urgency, the
wake order and back-off, the periodic review, NEEDS lines for the planner, and the sweep's
defence line. Fake game."""
from collections import Counter

import pytest

from autopilot import areas, focus as focus_mod, sweep as sweep_mod
from autopilot.delegate import Delegation
from autopilot.tools import build_server

RATING = {
    "evolution": {"factor": 0.31, "per_hour": 0.02,
                  "units_pct": {"small-biter": 54, "medium-biter": 17, "small-spitter": 29},
                  "next": {"at": 0.5, "units": ["big-biter", "big-spitter"], "eta_minutes": 570}},
    "bonuses": {"bullet": {"damage": 0.1, "speed": 0.1}},
    "spawners_charted": 3,
    "sites": [
        {"place": {"x": 40, "y": -12}, "turrets": {"gun-turret": 2},
         "weapons": [{"turret": "gun-turret", "ammo": "firearm-magazine", "n": 2}],
         "walls": {"total": 0}, "beats": 4.1, "verdict": "outgunned", "vs": "medium-biter",
         "reason": "gun-turret with firearm-magazine vs medium-biter ..."},
        {"place": {"x": -80, "y": 30}, "turrets": {"gun-turret": 6}, "weapons": {},
         "walls": {"total": 20, "facing": 8}, "beats": 12.5, "verdict": "marginal",
         "vs": "medium-biter", "reason": "...", "in_30_min": {"verdict": "outgunned",
                                                              "beats": 7.2}},
        {"place": {"x": 0, "y": 90}, "turrets": {"gun-turret": 8}, "weapons": [],
         "walls": {"total": 0}, "beats": 31, "verdict": "holds", "vs": "small-biter",
         "reason": "..."}],
    "sites_total": 3, "outgunned": 1, "marginal": 1,
    "nests_absorbing": [{"place": {"x": 180, "y": -20}, "spawners": 2, "worms": 1,
                         "threat": {"score": 6.5, "level": "low"}, "distance": 96,
                         "nearest_building": {"name": "stone-furnace",
                                              "position": {"x": 90, "y": -10}}}],
}
HOLDING = {"evolution": {"factor": 0.1, "per_hour": 0.01,
                         "next": {"at": 0.2, "units": ["medium-biter"], "eta_minutes": 600}},
           "spawners_charted": 4, "sites": [{"place": {"x": 0, "y": 0}, "verdict": "holds",
                                             "beats": 40}],
           "sites_total": 1, "outgunned": 0, "marginal": 0, "nests_absorbing": []}
OUTGUNNED = {"event": "defence_outgunned", "count": 1,
             "sites": [{"place": {"x": 40, "y": -12}, "verdict": "outgunned", "beats": 4}]}
STONE = {"event": "supply_short", "item": "stone", "machines": 6, "at": {"x": 1, "y": 1}}


# ------------------------------------------------------------------ the read

async def test_enemies_defence_reads_the_rating(tools, fake_game, live_run):
    fake_game.defence_reply = RATING
    r = await tools.call("enemies", {"defence": True})
    assert r["status"] == "ok" and r["sites"][0]["verdict"] == "outgunned"
    assert r["nests_absorbing"][0]["distance"] == 96 and r["sites"][1]["weapons"] == []
    assert fake_game.enemies_calls[-1] == {"defence": True}
    empty = await tools.call("enemies", {"defence": False})          # the usual read
    assert "units" in empty and fake_game.enemies_calls[-1] == {}


@pytest.mark.parametrize("args", [{"defence": "yes"}, {"defence": True, "x": 1, "y": 2},
                                  {"defence": True, "radius": 30}])
async def test_enemies_defence_bad_args(tools, fake_game, live_run, args):
    r = await tools.call("enemies", args)
    assert r["status"] == "error" and r["reason"] == "bad_args"


async def test_the_tool_describes_the_rating(tools):
    full = {t.name: t for t in await tools.list_tools()}
    desc = full["enemies"].description
    for word in ("holds", "marginal", "outgunned", "in_30_min", "nests_absorbing",
                 "defence_outgunned", "evolution_tier", "nest_absorbing_pollution"):
        assert word in desc
    assert "defence" in full["enemies"].input_schema["properties"]


# ------------------------------------------------------------------ alerts: area and urgency

def test_the_defence_alerts_wake_defence_and_pass_the_focus():
    for kind in ("defence_outgunned", "evolution_tier", "nest_absorbing_pollution",
                 "defence_review", "enemy_base_near", "pollution_near_spawners"):
        assert areas.area_of({"event": kind}, areas.AREAS) == "defence"
        assert focus_mod.is_urgent({"event": kind})
    f = focus_mod.make(0, 0, 50, None, "smelting", "done")
    far = {**OUTGUNNED, "sites": [{"place": {"x": 900, "y": 0}}]}
    assert focus_mod.split_event(f, far) == (far, None)
    assert "attack_base" in areas.EXTRA_TOOLS["defence"]
    assert "NEEDS:" in areas.GUIDES["defence"] and "evolution" in areas.GUIDES["research"]
    for kind in ("defence_outgunned", "evolution_tier", "nest_absorbing_pollution",
                 "defence_review"):
        assert kind in areas.ALERT_ASK and kind in areas.EVENT_DONE


# ------------------------------------------------------------------ defence first

def test_a_defence_alert_wakes_before_power_and_supply():
    now = [1000.0]
    w = areas.AreaWatch(areas.AREAS, cooldown_s=180, clock=lambda: now[0])
    w.add({"events": [STONE, {"event": "power_short", "network": 1}, OUTGUNNED]})
    assert w.due() == "defence"
    w.take("defence")
    assert w.due() == "power"


def test_a_fresh_defence_alert_is_not_held_back():
    now = [1000.0]
    w = areas.AreaWatch(areas.AREAS, cooldown_s=180, clock=lambda: now[0])
    for _ in range(3):                       # the same key woke it three times
        w.add({"events": [OUTGUNNED]})
        assert w.due() == "defence"
        w.take("defence")
        w.ended("defence", "blocked", "BLOCKED no piercing ammo yet")
        now[0] += areas.DEFENCE_COOLDOWN_S + 1   # the short defence cool-down, not 180 s
    w.add({"events": [OUTGUNNED]})
    assert w.due() == "defence"              # no back-off, no quiet for news
    assert not w.take_for_planner()
    w.take("defence")
    w.ended("defence", "blocked", "x")
    now[0] += areas.DEFENCE_COOLDOWN_S + 1
    old = {"event": "defences_low", "count": 1}  # not news: back-off and quiet as before
    w.add({"events": [old]})
    w.take("defence")
    w.ended("defence", "blocked", "x")
    now[0] += areas.DEFENCE_COOLDOWN_S + 1
    w.add({"events": [old]})
    assert w.due() is None and w.take_for_planner()


async def test_the_planner_delegation_waits_for_a_due_defence_alert(game, run, dsettings):
    dsettings.specialists = areas.AREAS
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=True)
    server = build_server(game, run, dsettings, delegation=d)
    server.watch.add({"events": [OUTGUNNED]})
    ran = []

    async def wake(spent_s):
        ran.append(server.watch.take(server.watch.due()))
        return {"area": "defence", "status": "done", "report": "DONE piercing ammo in"}

    server._wake_specialist = wake
    r = await server.dispatch("delegate", {"task": "build a smelter column", "done_when": "x"})
    assert r["status"] == "blocked" and r["reason"] == "defence_first"
    assert r["specialist"]["area"] == "defence" and ran == [OUTGUNNED] and not d.busy
    r = await server.dispatch("specialist", {"area": "supply", "task": "fix the stone"})
    assert r.get("reason") != "defence_first"  # nothing pending any more


# ------------------------------------------------------------------ the review

def test_the_review_wakes_only_when_something_does_not_hold():
    assert areas.review_event(HOLDING) is None
    assert areas.review_event({**HOLDING, "spawners_charted": 0, "outgunned": 1}) is None
    ev = areas.review_event(RATING)
    assert ev["event"] == "defence_review"
    assert [s["verdict"] for s in ev["sites"]] == ["outgunned", "marginal"]
    assert ev["nests"][0]["distance"] == 96 and "next" not in ev
    soon = {**HOLDING, "evolution": {**HOLDING["evolution"],
                                     "next": {"at": 0.2, "units": ["m"], "eta_minutes": 25}}}
    assert areas.review_event(soon)["next"]["eta_minutes"] == 25
    empty = {**HOLDING, "sites": [{"verdict": "holds", "empty": 2}]}
    assert areas.review_event(empty)["sites"][0]["empty"] == 2


async def test_the_review_reads_the_rating_every_15_game_minutes(game, run, dsettings,
                                                                  fake_game, live_run):
    dsettings.specialists = areas.AREAS
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    server = build_server(game, run, dsettings, delegation=d)
    fake_game.defence_reply = HOLDING
    game.last_tick = 1000
    await server._defence_review_if_due()
    n = len(fake_game.enemies_calls)
    assert n == 1 and server.watch.due() is None              # all holds: no wake, no model
    game.last_tick = 1000 + areas.REVIEW_TICKS - 1
    await server._defence_review_if_due()
    assert len(fake_game.enemies_calls) == n                   # not yet
    fake_game.defence_reply = RATING
    game.last_tick = 1000 + areas.REVIEW_TICKS
    await server._defence_review_if_due()
    assert server.watch.due() == "defence"
    assert server.watch.pending["defence"]["event"] == "defence_review"


# ------------------------------------------------------------------ NEEDS for the planner

def test_needs_lines_of_a_defence_report_go_to_the_planner_first():
    report = ("BLOCKED the north site stays marginal\n- NEEDS: piercing-rounds-magazine: an "
              "assembler line, 1/s; copper and steel\nNEEDS: stone-wall\nother text")
    need = areas.defence_needs(report)
    assert [n["item"] for n in need] == ["piercing-rounds-magazine", "stone-wall"]
    assert need[0]["verdict"] == "defence_needs" and "1/s" in need[0]["detail"]["why"]
    w = areas.AreaWatch(areas.AREAS, cooldown_s=0)
    w.needs.append({"item": "stone", "verdict": "no_producer", "detail": {}})
    w.add({"events": [OUTGUNNED]})
    w.take("defence")
    w.ended("defence", "blocked", report)
    got = w.take_needs()
    assert [n["item"] for n in got] == ["piercing-rounds-magazine", "stone-wall", "stone"]
    w.add({"events": [STONE]})
    w.take("supply")
    w.ended("supply", "blocked", "NEEDS: x")              # only defence reports are parsed
    assert w.take_needs() is None


# ------------------------------------------------------------------ the sweep

def test_the_sweep_defence_line_carries_the_rating():
    out, _ = sweep_mod.build(reason="asked", tick=100, overview_reply={"groups": [], "swept": True},
                             spm=None, power=None, held=[], tally=Counter({"attacked": 2}),
                             destroyed=Counter(), state={}, rating=RATING)
    line = out["defence"]
    print(line)
    assert line.startswith("attacked 2; evolution 0.31 (+0.02/h), big-biter/big-spitter from 0.5")
    assert "sites 1 outgunned, 1 marginal of 3 (outgunned @40,-12 vs medium-biter" in line
    assert "1 outgunned in 30 min" in line
    assert "nests absorbing pollution 1 (nearest 96 tiles, threat low)" in line
    out, _ = sweep_mod.build(reason="asked", tick=100, overview_reply={"groups": []}, spm=None,
                             power=None, held=[], tally=Counter(), destroyed=Counter(),
                             state={}, rating=HOLDING)
    assert out["defence"] == "evolution 0.1 (+0.01/h), medium-biter from 0.2 in ~600 min; " \
                             "all 1 sites hold"
    import json
    assert len(json.dumps(out)) < sweep_mod.SIZE_BYTES


async def test_the_sweep_reads_the_rating(tools, fake_game, live_run):
    fake_game.defence_reply = RATING
    out = await tools.server._sweep("asked")
    assert "nests absorbing pollution" in out["defence"]


async def test_an_open_defence_need_holds_other_delegations_until_one_takes_it_on(game, run,
                                                                                 dsettings):
    dsettings.specialists = areas.AREAS
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=True)
    server = build_server(game, run, dsettings, delegation=d)
    started = []

    async def start(task, *a, **k):
        started.append(task)
        return {"status": "done", "report": "DONE"}

    d.start = start
    w = server.watch
    w.ended("defence", "blocked", "BLOCKED: no ammo\nNEEDS: firearm-magazine: 150 for the creep")
    r = await server.dispatch("delegate", {"task": "build green science", "done_when": "x"})
    assert r["status"] == "blocked" and r["reason"] == "defence_need_first", r
    assert r["needs"][0]["item"] == "firearm-magazine" and not started
    r = await server.dispatch("specialist", {"area": "supply", "task": "fix the stone"})
    assert r.get("reason") == "defence_need_first"
    r = await server.dispatch("specialist", {"area": "power", "task": "the boiler is out"})
    assert r.get("reason") != "defence_need_first"            # power is never held back
    r = await server.dispatch("delegate", {"task": "Hand-craft 150 firearm magazines and load "
                                                   "the creep turrets", "done_when": "x"})
    assert r.get("reason") is None and len(started) == 2       # the power task, then this
    r = await server.dispatch("delegate", {"task": "build green science", "done_when": "x"})
    assert r.get("reason") is None and len(started) == 3       # taken on: closed


def test_a_later_defence_report_without_needs_closes_them():
    w = areas.AreaWatch(areas.AREAS, cooldown_s=180, clock=lambda: 0.0)
    w.ended("defence", "blocked", "NEEDS: gun-turret: 8 for the creep")
    assert [n["item"] for n in w.defence_gate("build a smelter")] == ["gun-turret"]
    w.ended("defence", "done", "DONE: nest cleared")
    assert w.defence_gate("build a smelter") == []
    w.ended("supply", "blocked", "NEEDS: gun-turret: not a defence report")
    assert w.defence_gate("build a smelter") == []


def test_a_needs_line_names_an_item_or_is_ignored():
    got = areas.defence_needs("NEEDS: **firearm-magazine**: 150 for the creep\n"
                              "NEEDS: ** Nothing new. The outposts stay hand-topped\n"
                              "- NEEDS: `Gun-Turret`: 4 more")
    assert [n["item"] for n in got] == ["firearm-magazine", "gun-turret"]
