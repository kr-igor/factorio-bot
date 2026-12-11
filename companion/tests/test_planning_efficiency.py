"""planning/efficiency.py: the balance per item and the ratio fixes from the mod's measured groups."""
from autopilot.planning.efficiency import analyse


def grp(name, recipe, count, util, full_in, full_out, states=None):
    return {"name": name, "recipe": recipe, "count": count, "utilisation": util,
            "states": states or ({"working": util} if util < 1 else {}),
            "full_in": full_in, "full_out": full_out}


def reply(groups, imports=None, belts=None, window=60, exports=None):
    return {"groups": groups, "imports": imports or {}, "exports": exports or {},
            "belts": belts or [], "window_s": window, "utilisation": 0.5}


# 2 gear assemblers (am2: 0.75 speed -> 0.75 gears/s each, 1.5 plates/s each);
# 3 pipe-ish consumers of gears wanting 3.6/s in total
def test_short_gives_machine_count_and_names_idle_upstream():
    r = analyse(reply([
        grp("assembling-machine-2", "iron-gear-wheel", 2, 1.0, {"iron-plate": 3.0},
            {"iron-gear-wheel": 1.5}),
        grp("assembling-machine-2", "transport-belt", 3, 0.4, {"iron-gear-wheel": 3.6},
            {"transport-belt": 7.2}, {"working": 0.4, "no_ingredients": 0.6}),
        grp("stone-furnace", "iron-plate", 4, 0.3, {"iron-ore": 0.6}, {"iron-plate": 6.0},
            {"working": 0.3, "output_full": 0.7}),
    ]))
    gear = next(i for i in r["items"] if i["item"] == "iron-gear-wheel")
    assert gear["status"] == "short" and gear["gap_s"] == 2.1
    assert gear["fix"]["add"] == {"group": "assembling-machine-2:iron-gear-wheel", "machines": 3}
    assert "assembling-machine-2" in gear["gap_machines"]
    assert gear["fix"]["already_idle"] == ["stone-furnace:iron-plate"]
    assert r["groups"][0]["group"] == "stone-furnace:iron-plate"  # lowest utilisation first
    assert r["groups"][1]["limited_by"] == "no_ingredients"


def test_balanced_is_not_listed():
    r = analyse(reply([
        grp("assembling-machine-2", "iron-gear-wheel", 4, 1.0, {"iron-plate": 6.0},
            {"iron-gear-wheel": 3.0}),
        grp("assembling-machine-2", "transport-belt", 2, 1.0, {"iron-gear-wheel": 3.0},
            {"transport-belt": 6.0}),
    ]))
    assert [i["item"] for i in r["items"] if i["item"] == "iron-gear-wheel"] == []
    assert r["items_balanced"] >= 1


def test_import_covers_gap_and_short_import_asks_for_input():
    g = [grp("assembling-machine-2", "transport-belt", 2, 0.5, {"iron-gear-wheel": 3.0},
             {"transport-belt": 6.0}, {"working": 0.5, "no_ingredients": 0.5})]
    full = [dict(g[0], utilisation=1.0, states={})]
    assert analyse(reply(full, imports={"iron-gear-wheel": 3.0}))["items"] == []
    r = analyse(reply(g, imports={"iron-gear-wheel": 1.0}))
    item = r["items"][0]
    assert item["status"] == "short" and item["fix"] == {"raise_input_s": 2.0}


def test_saturated_input_belt_names_the_upgrade():
    g = [grp("assembling-machine-2", "transport-belt", 8, 0.5, {"iron-gear-wheel": 16.0},
             {"transport-belt": 32.0})]
    r = analyse(reply(g, imports={"iron-gear-wheel": 15.0}, belts=[
        {"kind": "in", "belt": "transport-belt", "capacity_s": 15, "fill": 0.97,
         "lane_fill": {"left": 1.0, "right": 0.94}}]))
    fix = r["items"][0]["fix"]
    assert fix["raise_input_s"] == 1.0
    assert fix["input_belt_full"]["upgrade_to"] == {"belt": "fast-transport-belt", "capacity_s": 30}
    assert r["belts"][0]["saturated"] is True


def test_one_full_lane_is_flagged():
    r = analyse(reply([], belts=[{"kind": "in", "belt": "transport-belt", "capacity_s": 15,
                                  "fill": 0.55, "lane_fill": {"left": 1.0, "right": 0.1}}]))
    assert r["belts"][0]["one_lane_full"] == ["left"] and "saturated" not in r["belts"][0]


def test_over_supply_says_how_many_machines_to_remove():
    r = analyse(reply([
        grp("assembling-machine-2", "iron-gear-wheel", 6, 0.5, {"iron-plate": 9.0},
            {"iron-gear-wheel": 4.5}, {"working": 0.5, "output_full": 0.5}),
        grp("assembling-machine-2", "transport-belt", 1, 1.0, {"iron-gear-wheel": 1.5},
            {"transport-belt": 3.0}),
    ]))
    gear = next(i for i in r["items"] if i["item"] == "iron-gear-wheel")
    assert gear["status"] == "over" and gear["excess_s"] == 3.0
    assert gear["fix"]["remove"] == {"group": "assembling-machine-2:iron-gear-wheel", "machines": 4}


def test_exports_are_not_excess():
    g = [grp("assembling-machine-2", "iron-gear-wheel", 6, 0.5, {}, {"iron-gear-wheel": 4.5}),
         grp("assembling-machine-2", "transport-belt", 1, 1.0, {"iron-gear-wheel": 1.5}, {})]
    assert analyse(reply(g, exports={"iron-gear-wheel": 3.0}))["items"] == []


def test_supply_exists_but_consumers_starved_is_transport():
    r = analyse(reply([
        grp("assembling-machine-2", "iron-gear-wheel", 2, 0.5, {}, {"iron-gear-wheel": 3.0},
            {"working": 0.5, "output_full": 0.5}),
        grp("assembling-machine-2", "transport-belt", 2, 0.4, {"iron-gear-wheel": 3.0}, {},
            {"working": 0.4, "no_ingredients": 0.6}),
    ]))
    it = r["items"][0]
    assert it["status"] == "not_arriving" and it["fix"]["producers_output_full"] == 0.5


def test_starved_producer_points_at_its_missing_inputs():
    r = analyse(reply([
        grp("assembling-machine-2", "iron-gear-wheel", 1, 0.3, {"iron-plate": 1.5},
            {"iron-gear-wheel": 0.75}, {"working": 0.3, "no_ingredients": 0.7}),
        grp("assembling-machine-2", "transport-belt", 2, 0.2, {"iron-gear-wheel": 3.0}, {}),
        grp("stone-furnace", "iron-plate", 1, 1.0, {}, {"iron-plate": 0.31}),
    ]))
    gear = next(i for i in r["items"] if i["item"] == "iron-gear-wheel")
    assert gear["fix"]["inputs_short"] == ["iron-plate"]
    assert "fix its inputs first" in gear["fix"]["note"]


def test_lists_capped_and_short_window_noted():
    groups = [grp("assembling-machine-1", f"r{i}", 1, 0.1, {f"i{i}": 1.0}, {f"o{i}": 1.0})
              for i in range(30)]
    r = analyse(reply(groups, window=3))
    assert len(r["groups"]) == 12 and r["groups_more"] == 18 and r["items_total"] == 30
    assert len(r["items"]) == 12 and "notes" in r
