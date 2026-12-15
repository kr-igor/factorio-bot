"""repair and the buildings_damaged alert, companion side: the schema and groups, the argument
checks (a bad call never reaches the game), the args that go to the game, the report's empty
lists, and the alert's routing (defence specialist, urgent, fresh news)."""
import pytest

from autopilot import areas, delegate
from autopilot import focus as focus_mod
from autopilot.tools import ACTION_TOOLS

DAMAGED = {"event": "buildings_damaged", "count": 2,
           "worst": [{"name": "gun-turret", "unit_number": 7, "position": {"x": 900, "y": 0},
                      "health_pct": 20}],
           "places": [{"place": {"x": 912, "y": 16}, "count": 2}]}


async def test_schema_and_groups(tools):
    assert "repair" in ACTION_TOOLS
    listed = {t.name: t for t in await tools.list_tools()}
    s = listed["repair"].input_schema
    assert set(s["properties"]) == {"x", "y", "radius", "why"}
    assert set(s["required"]) == {"x", "y", "why"}
    assert "repair" in areas.EXTRA_TOOLS["defence"]
    assert "repair" not in delegate.EXECUTOR_TOOLS


@pytest.mark.parametrize("args", [
    {"x": 1, "y": 2},                              # no why
    {"x": 1, "why": "w"},
    {"x": "a", "y": 2, "why": "w"},
    {"x": 1, "y": 2, "radius": 0, "why": "w"},
    {"x": 1, "y": 2, "radius": 65, "why": "w"},
])
async def test_bad_args_never_reach_the_game(tools, fake_game, args):
    received = len(fake_game.received)
    r = await tools.call("repair", args)
    assert r.get("status") == "error" or r.get("reason") == "bad_args" or "error" in str(r)
    assert len(fake_game.received) == received


async def test_args_go_to_the_game_and_empty_lists_come_back_as_lists(tools, fake_game):
    fake_game.set_outcome("repair", "finished", None, 240,
                          {"repaired": 2, "targets": 2, "remaining": {}, "remaining_total": 0,
                           "packs_used": 1.5, "packs_left": 8, "health_restored": 450})
    r = await tools.call("repair", {"x": 10, "y": -4, "why": "w"})
    assert r["status"] == "finished", r
    assert r["report"]["remaining"] == [] and r["report"]["packs_used"] == 1.5
    await tools.call("repair", {"x": 10, "y": -4, "radius": 30, "why": "w"})
    assert fake_game.acts == [("repair", {"x": 10, "y": -4}),
                              ("repair", {"x": 10, "y": -4, "radius": 30})]


async def test_blocked_reasons_pass_through(tools, fake_game):
    fake_game.set_outcome("repair", "blocked", "no_repair_packs", 60,
                          {"repaired": 1, "remaining": [{"name": "stone-wall", "unit_number": 3,
                                                         "position": {"x": 1, "y": 1},
                                                         "health_pct": 40}],
                           "remaining_total": 1, "packs_left": 0})
    r = await tools.call("repair", {"x": 1, "y": 2, "why": "w"})
    assert (r["status"], r["reason"]) == ("blocked", "no_repair_packs")
    assert r["report"]["remaining"][0]["health_pct"] == 40


def test_buildings_damaged_wakes_defence_is_urgent_and_fresh():
    assert areas.area_of(DAMAGED, areas.AREAS) == "defence"
    assert focus_mod.is_urgent(DAMAGED)
    f = focus_mod.make(0, 0, 50, None, "smelting", "done")
    assert focus_mod.split_event(f, DAMAGED) == (DAMAGED, None)      # passes the focus
    assert "buildings_damaged" in areas.FRESH_DEFENCE
    assert "repair" in areas.ALERT_ASK["buildings_damaged"]
    assert "buildings_damaged" in areas.EVENT_DONE
    assert "repair" in areas.GUIDES["defence"]
    text = areas.alert_text(DAMAGED)
    assert "Repair" in text and "gun-turret" in text


def test_a_damaged_alert_wakes_defence_before_power():
    now = [1000.0]
    w = areas.AreaWatch(areas.AREAS, cooldown_s=180, clock=lambda: now[0])
    w.add({"events": [{"event": "power_short", "network": 1}, DAMAGED]})
    assert w.due() == "defence"
