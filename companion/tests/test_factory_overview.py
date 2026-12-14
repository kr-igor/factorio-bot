"""area_status with no area: the factory overview (overview.py over the mod's ap_overview)."""
import json

from autopilot import overview
from autopilot.areas import AreaWatch
from autopilot.planning.gamedata import GameData
from fake_game import SNAPSHOT

GD = GameData.load(SNAPSHOT)


def group(label="electronic-circuit", count=4, pct=50, x=40, y=-20, **kw):
    return {"label": label, "machines": kw.pop("machines", {"assembling-machine-2": count}),
            "count": count, "x1": x, "y1": y, "x2": x + 9, "y2": y + 3, "working_pct": pct,
            "sampled": count, **kw}


def test_rate_at_base_speed_and_now():
    # green circuits: 0.5 s per 1 circuit; assembling machine 2 speed 0.75: 1.5/s each
    product, mx = overview.max_rate(group(count=4), GD)
    assert product == "electronic-circuit" and abs(mx - 6.0) < 1e-6
    line = overview.module_line(group(count=4, pct=50, idle={"no_ingredients": 40},
                                      missing={"copper-cable": 9, "iron-plate": 2}), GD, [])
    assert line == ("electronic-circuit x4 @44,-18: 50% working, ~3 of 6/s; "
                    "no_ingredients 40% (copper-cable, iron-plate)")


def test_down_machines_unsampled_mining_and_labs():
    assert overview.module_line(group(pct=None), GD, []).endswith("not sampled yet")
    line = overview.module_line(group(pct=50, down={"no_power": 2}), GD, [])
    assert line.endswith("; no_power 2")
    drills = group(label="iron-ore", machines={"electric-mining-drill": 6}, count=6, pct=30)
    assert overview.module_line(drills, GD, []) == "iron-ore mining x6 @44,-18: 30% working"
    labs = group(label="research", machines={"lab": 10}, count=10, pct=100)
    assert overview.ok_entry(labs, GD, []) == "labs x10"


def test_a_mining_module_running_out_says_so_and_is_not_fine():
    drills = group(label="iron-ore", machines={"electric-mining-drill": 6}, count=6, pct=100,
                   ore_minutes=25)
    assert overview.module_line(drills, GD, []) == ("iron-ore mining x6 @44,-18: 100% working; "
                                                    "ore ~25 min left")
    assert not overview.fine(drills)
    assert overview.fine({**drills, "ore_minutes": None})


def test_the_smallest_plan_holding_the_machines_names_the_module():
    g = group(x=10, y=10)
    recs = [
        {"name": "big", "plan": {"entities": [
            {"name": "assembling-machine-2", "x": 0, "y": 0, "recipe": "electronic-circuit"},
            {"name": "assembling-machine-2", "x": 60, "y": 60, "recipe": "electronic-circuit"}]}},
        {"name": "green_v2", "plan": {"entities": [
            {"name": "assembling-machine-2", "x": 10.5, "y": 10.5, "recipe": "electronic-circuit"},
            {"name": "assembling-machine-2", "x": 19.5, "y": 13.5, "recipe": "electronic-circuit"}]}},
        {"name": "gears", "plan": {"entities": [  # covers it, but another recipe
            {"name": "assembling-machine-2", "x": 9, "y": 9, "recipe": "iron-gear-wheel"},
            {"name": "assembling-machine-2", "x": 20, "y": 14, "recipe": "iron-gear-wheel"}]}},
        {"name": "belt", "plan": {"lines": []}},
    ]
    boxes = overview.plan_boxes(recs)
    assert [b["name"] for b in boxes] == ["big", "green_v2", "gears"]
    assert overview.plan_of(g, boxes, "recipe") == "green_v2"
    assert overview.module_line(g, GD, boxes).startswith("green_v2 electronic-circuit x4")
    assert overview.plan_of(group(x=100, y=100), boxes, "recipe") is None


def test_build_splits_fine_from_not_fine_and_stays_short():
    groups = [group(pct=40 + i, x=i * 30) for i in range(15)] + \
             [group(label="iron-gear-wheel", pct=95, x=500 + i * 30, count=2) for i in range(30)]
    power = {"networks": [{"network": 7, "satisfaction": 0.8, "demand_w": 12e6,
                           "production_max_w": 9e6}, {"network": 9, "demand_w": 0}]}
    research = {"current": "logistics-2", "progress": 0.456, "queue": ["logistics-2", "steel"]}
    w = AreaWatch(("supply",))
    w.pending["supply"] = {"event": "supply_short", "item": "iron-plate"}
    w.quiet[("supply", "supply_short", "copper-plate")] = (1e18, "blocked", "no ore")
    r = overview.build({"groups": groups, "groups_total": 60, "swept": True, "tick": 5},
                       GD, [], power, research, w)
    assert len(r["modules"]) == overview.MODULE_LINES
    assert r["modules"][0].startswith("electronic-circuit x4 @4")
    assert len(r["fine"]) == overview.OK_ENTRIES and r["fine"][0].startswith("iron-gear-wheel x2")
    assert r["modules_not_listed"] == 60 - overview.MODULE_LINES - overview.OK_ENTRIES
    assert r["power"] == ["network 7: 80% satisfied, demand 12.0 of 9.0 MW max"]
    assert r["research"] == "logistics-2 46%, 1 more queued"
    assert r["alerts"] == ["supply_short iron-plate (pending, supply)",
                           "supply_short copper-plate (supply: blocked)"]
    assert len(json.dumps(r)) < 2048
    empty = overview.build({"groups": [], "groups_total": 0, "swept": False}, None, [], None,
                           {"current": None}, None)
    assert empty["note"].startswith("no machine sweep yet") and \
        empty["research"] == "nothing is being researched"


# ------------------------------------------------------------------ through the server

async def test_area_status_with_no_area_is_the_overview(tools, fake_game, live_run):
    fake_game.overview_reply = {"groups": [group(label="iron-gear-wheel", pct=20,
                                                 machines={"assembling-machine-1": 4}),
                                           group(label="iron-gear-wheel", pct=100, x=200)],
                                "groups_total": 2, "swept": True}
    r = await tools.call("area_status", {})
    assert r["status"] == "ok", r
    assert r["modules"][0].startswith("iron-gear-wheel x4 @44,-18: 20% working")
    assert r["fine"][0].startswith("iron-gear-wheel x4")
    r2 = await tools.call("area_status", {})
    assert r2["fine"] == "unchanged since you last saw it"   # a repeat of the fine list
    assert r2["modules"] == r["modules"]
    bad = await tools.call("area_status", {"x1": 0, "y1": 0})
    assert bad["status"] == "error" and "none for the whole factory" in bad["detail"]


async def test_overview_on_another_surface(tools, fake_game, live_run):
    r = await tools.call("area_status", {"surface": "vulcanus"})
    assert r["status"] == "ok"
    assert ("overview", {"surface": "vulcanus"}) in fake_game.surface_calls
