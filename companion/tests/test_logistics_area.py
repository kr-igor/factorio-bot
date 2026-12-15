"""The logistics area: its triggers and wake order (after defence and power), its tools (remote
view only), NEEDS lines to the planner, focus urgency of its alerts, the network tool's
logistics / targets / ready modes and the remote set_requests / upgrade orders / place_block
arguments, the sweep's logistics line, and the planner's robot-ready rule."""
import json

import pytest

from autopilot import areas, focus as focus_mod, launcher, sweep as sweep_mod
from autopilot.delegate import Delegation
from autopilot.tools import build_server

from test_areas import names, spec  # noqa: F401 (fixture)


# ------------------------------------------------------------------ area, triggers, order

def test_logistics_is_an_area_and_owns_its_alerts():
    assert "logistics" in areas.AREAS and areas.parse_areas("logistics") == ("logistics",)
    for ev in ("logistics_short", "robots_short", "storage_full", "coverage_gap"):
        assert areas.area_of({"event": ev}, areas.AREAS) == "logistics"
    # robots' ghosts: logistics when it is on, supply otherwise
    assert areas.area_of({"event": "construction_stalled"}, areas.AREAS) == "logistics"
    assert areas.area_of({"event": "construction_stalled"}, ("supply",)) == "supply"
    assert "logistics" in areas.GUIDES and "NEEDS:" in areas.GUIDES["logistics"]
    for ev in ("coverage_gap", "logistics_short", "robots_short", "storage_full"):
        assert ev in areas.ALERT_ASK


def test_wake_order_is_defence_power_logistics_then_the_rest():
    now = [0.0]
    w = areas.AreaWatch(areas=areas.AREAS, cooldown_s=0, clock=lambda: now[0])
    assert w.order()[:3] == ("defence", "power", "logistics")
    w.add({"events": [{"event": "supply_short", "item": "iron-plate"},
                      {"event": "logistics_short", "count": 1, "items": []},
                      {"event": "research_finished"}]})
    assert w.due() == "logistics"
    w.add({"events": [{"event": "power_short", "network": 1}]})
    assert w.due() == "power"
    w.add({"events": [{"event": "attacked", "position": {"x": 1, "y": 1}}]})
    assert w.due() == "defence"
    w.take("defence")
    w.ended("defence")
    w.take("power")
    w.ended("power")
    assert w.due() == "logistics"


def test_a_logistics_report_hands_needs_lines_to_the_planner():
    w = areas.AreaWatch(areas=areas.AREAS, cooldown_s=0)
    w.add({"events": [{"event": "logistics_short", "count": 1, "items": []}]})
    w.take("logistics")
    w.ended("logistics", "blocked", "Roboports placed.\nNEEDS: repair-pack: none made, 0 in "
                                    "storage\n- NEEDS: construction-robot: 12 for 300 jobs")
    need = w.take_needs()
    assert [n["item"] for n in need] == ["repair-pack", "construction-robot"]
    assert all(n["verdict"] == "logistics_needs" and n["detail"]["area"] == "logistics"
               for n in need)
    assert areas.area_needs("no needs here", "logistics") == []
    assert areas.defence_needs("NEEDS: ammo: x")[0]["verdict"] == "defence_needs"


async def test_the_logistics_specialist_works_from_remote_view_only(game, run, spec):
    d = Delegation(timeline=run.timeline, game=game, starter=None, executor=False)
    tools = await names(build_server(game, run, spec, role="specialist", delegation=d,
                                     area="logistics"))
    assert {"network", "place_ghost", "deconstruct_mark", "set_requests", "upgrade",
            "rebuild_list", "area_notes"} <= tools
    for hands in ("walk_to", "ride", "mine", "place", "insert", "take", "service"):
        assert hands not in tools, hands
    supply = await names(build_server(game, run, spec, role="specialist", delegation=d,
                                      area="supply"))
    assert "walk_to" in supply


def test_the_specialists_paragraph_names_logistics():
    text = launcher.render_system_prompt("x", specialists=areas.AREAS)
    assert "logistics" in text


# ------------------------------------------------------------------ focus

FOCUS = focus_mod.Focus(0, 0, 50, "nauvis", "build smelting", "smelting runs")


def gap(attacked=False):
    site = {"place": {"x": 400, "y": 400}, "x1": 384, "y1": 384, "x2": 416, "y2": 416,
            "buildings": 3, "names": ["gun-turret"]}
    if attacked:
        site["attacked"] = True
    return {"event": "coverage_gap", "count": 3, "sites": [site], "roboports": 2,
            "surface": "nauvis"}


def test_only_an_attacked_coverage_gap_is_urgent():
    assert focus_mod.is_urgent(gap(attacked=True))
    assert not focus_mod.is_urgent(gap())
    assert focus_mod.split_event(FOCUS, gap(attacked=True)) == (gap(attacked=True), None)
    assert focus_mod.split_event(FOCUS, gap()) == (None, gap())


@pytest.mark.parametrize("kind", ["logistics_short", "robots_short", "storage_full"])
def test_whole_network_alerts_wait_for_the_sweep_while_focused(kind):
    ev = {"event": kind, "surface": "nauvis"}
    assert not focus_mod.is_urgent(ev)
    assert focus_mod.split_event(FOCUS, ev) == (None, ev)
    assert focus_mod.split_event(None, ev) == (ev, None)


# ------------------------------------------------------------------ the tools

async def test_network_modes_reach_the_game(tools, fake_game):
    for args, sent in (({"logistics": True}, {"logistics": True}),
                       ({"ready": True, "surface": "nauvis"}, {"ready": True, "surface": "nauvis"}),
                       ({"targets": {"repair-pack": 200, "transport-belt": 0}},
                        {"targets": {"repair-pack": 200, "transport-belt": 0}}),
                       ({"targets": {}}, {"targets": {}})):
        fake_game.network_calls.clear()
        r = await tools.call("network", args)
        assert r["status"] == "ok", r
        assert fake_game.network_calls == [sent], (args, fake_game.network_calls)


@pytest.mark.parametrize("args", [
    {"logistics": True, "ready": True},
    {"logistics": True, "x": 1, "y": 2},
    {"targets": {"Repair Pack": 1}},
    {"targets": {"repair-pack": -1}},
    {"targets": {"repair-pack": 1.5}},
    {"targets": [["repair-pack", 1]]},
    {"targets": {f"item-{i}": 1 for i in range(41)}},
    {"ready": "yes"},
])
async def test_network_mode_refusals_never_reach_the_game(tools, fake_game, args):
    fake_game.network_calls.clear()
    r = await tools.call("network", args)
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.network_calls == []


async def test_the_logistics_read_has_its_lists_as_lists(tools, fake_game):
    fake_game.network_reply = {"surface": "nauvis", "roboports": 0, "targets": {},
                               "unfilled": {}, "storage": {}, "construction": {"total": 0},
                               "coverage": {"gaps": {}, "uncovered": 0},
                               "congestion": {"worst": {}}, "rebuild": {"pending": 0}}
    r = await tools.call("network", {"logistics": True})
    assert r["targets"] == [] and r["unfilled"] == [] and r["coverage"]["gaps"] == []
    assert r["congestion"]["worst"] == []


async def test_set_requests_takes_a_surface(tools, fake_game):
    r = await tools.call("set_requests", {"unit_number": 5, "why": "w", "surface": "nauvis",
                                          "requests": [{"item": "repair-pack", "count": 50}]})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("set_requests", {"unit_number": 5, "surface": "nauvis",
                                                   "requests": [{"item": "repair-pack",
                                                                 "count": 50}]})


GOOD = {"x1": 0, "y1": 0, "x2": 10, "y2": 10, "from": "inserter", "to": "fast-inserter",
        "why": "roll out"}


async def test_upgrade_orders_for_robots_reach_the_game(tools, fake_game):
    r = await tools.call("upgrade", {**GOOD, "robots": True, "surface": "nauvis"})
    assert r["status"] == "finished", r
    assert fake_game.acts[-1] == ("upgrade", {"x1": 0, "y1": 0, "x2": 10, "y2": 10,
                                              "from": "inserter", "to": "fast-inserter",
                                              "robots": True, "surface": "nauvis"})


@pytest.mark.parametrize("patch", [{"robots": "yes"}, {"surface": "nauvis"},
                                   {"robots": False, "surface": "nauvis"}])
async def test_upgrade_order_refusals(tools, fake_game, patch):
    r = await tools.call("upgrade", {**GOOD, **patch})
    assert r["status"] == "error" and r["reason"] == "bad_args", r
    assert fake_game.acts == []


# ------------------------------------------------------------------ the sweep

READY = {"ready": False, "surface": "nauvis",
         "reasons": ["7 buildings outside construction coverage in 2 sites (largest at 224,208)",
                     "short: repair-pack 10/100", "destroyed buildings wait: 3 need stone-furnace",
                     "1 sites outgunned, 0 marginal (worst at 50,60)"],
         "checks": {"coverage": False},
         "summary": {"roboports": 4, "construction": {"available": 18, "total": 20},
                     "logistic": {"available": 5, "total": 10}, "jobs": 12, "uncovered": 7,
                     "gap_sites": 2, "short": ["repair-pack"], "storage_pct": 40,
                     "congested": 1, "rebuild_pending": 3}}


def test_the_sweep_logistics_line():
    line = sweep_mod.logistics_line(READY)
    print(line)
    assert line.startswith("robot-ready no; 7 buildings outside coverage in 2 sites")
    assert "robots 18/20 construction, 5/10 logistic, 12 jobs, 1 roboports congested" in line
    assert "short: repair-pack" in line and "why: 7 buildings" in line and "(+1)" in line
    ok = {**READY, "ready": True, "reasons": [],
          "summary": {**READY["summary"], "uncovered": 0, "short": [], "jobs": 0,
                      "congested": 0}}
    assert sweep_mod.logistics_line(ok) == ("robot-ready yes; coverage complete; robots 18/20 "
                                            "construction, 5/10 logistic")
    worst = {**READY, "reasons": ["a" * 200] * 6,
             "summary": {**READY["summary"], "short": ["x" * 40] * 8}}
    assert len(sweep_mod.logistics_line(worst)) <= sweep_mod.LOGISTICS_CHARS
    early = {**READY, "summary": {**READY["summary"], "roboports": 0}}
    assert sweep_mod.logistics_line(early) is None
    assert sweep_mod.logistics_line(None) is None


def test_the_sweep_carries_the_line_and_stays_small():
    out, _ = sweep_mod.build(reason="asked", tick=100, overview_reply={"groups": [],
                                                                         "swept": True},
                             spm=None, power=None, held=[], tally=__import__("collections")
                             .Counter(), destroyed=__import__("collections").Counter(),
                             state={}, logistics=READY)
    assert out["logistics"].startswith("robot-ready no")
    assert len(json.dumps(out)) < sweep_mod.SIZE_BYTES


async def test_a_sweep_reads_the_robot_ready_verdict(tools, fake_game):
    fake_game.network_reply = READY
    r = await tools.call("focus", {"sweep": True})
    assert r["status"] == "ok", r
    assert r["sweep"]["logistics"].startswith("robot-ready no"), r["sweep"]
    assert {"ready": True} in fake_game.network_calls


# ------------------------------------------------------------------ the planner's rule

def test_the_planner_leaves_a_planet_only_when_it_is_robot_ready():
    text = launcher.system_prompt_template()
    assert "robot-ready (`network {ready: true}`)" in text
