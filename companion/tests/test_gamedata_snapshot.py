"""The committed prototype snapshot (tests/data/game-2.1.25.json, written by
ingame/snapshot_gamedata.py from ap_dump) against the numbers the green-science plan measured
(docs/archive/superpowers/plans/2026-12-08-green-science.md, "Measured on 2.1.25 + Space Age"). The
planning tools and their tests rely on these numbers: a game update that changes one fails here.

`measured_mismatches(data)` is shared with the in-game test (tests_ingame/test_ingame_facts.py),
which runs it on a live ap_dump."""
import json
from pathlib import Path

import pytest

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"

# recipe: (seconds, {ingredient: amount}, {product: amount})
RECIPES = {
    "logistic-science-pack": (6, {"inserter": 1, "transport-belt": 1},
                              {"logistic-science-pack": 1}),
    "automation-science-pack": (5, {"copper-plate": 1, "iron-gear-wheel": 1},
                                {"automation-science-pack": 1}),
    "inserter": (0.5, {"iron-plate": 1, "iron-gear-wheel": 1, "electronic-circuit": 1},
                 {"inserter": 1}),
    "transport-belt": (0.5, {"iron-plate": 1, "iron-gear-wheel": 1}, {"transport-belt": 2}),
    "iron-gear-wheel": (0.5, {"iron-plate": 2}, {"iron-gear-wheel": 1}),
    "electronic-circuit": (0.5, {"iron-plate": 1, "copper-cable": 3}, {"electronic-circuit": 1}),
    "copper-cable": (0.5, {"copper-plate": 1}, {"copper-cable": 2}),
    "iron-plate": (3.2, {"iron-ore": 1}, {"iron-plate": 1}),
    "copper-plate": (3.2, {"copper-ore": 1}, {"copper-plate": 1}),
    "steel-plate": (16, {"iron-plate": 5}, {"steel-plate": 1}),
    "assembling-machine-1": (0.5, {"iron-plate": 9, "iron-gear-wheel": 5,
                                   "electronic-circuit": 3}, {"assembling-machine-1": 1}),
    "assembling-machine-2": (0.5, {"steel-plate": 2, "iron-gear-wheel": 5,
                                   "electronic-circuit": 3, "assembling-machine-1": 1},
                             {"assembling-machine-2": 1}),
    "electric-mining-drill": (2, {"iron-plate": 10, "iron-gear-wheel": 5,
                                  "electronic-circuit": 3}, {"electric-mining-drill": 1}),
    "lab": (2, {"iron-gear-wheel": 10, "electronic-circuit": 10, "transport-belt": 4},
            {"lab": 1}),
    "boiler": (0.5, {"stone-furnace": 1, "pipe": 4}, {"boiler": 1}),
    "steam-engine": (0.5, {"iron-plate": 10, "iron-gear-wheel": 8, "pipe": 5},
                     {"steam-engine": 1}),
    "offshore-pump": (0.5, {"iron-gear-wheel": 2, "pipe": 3}, {"offshore-pump": 1}),
    "pipe-to-ground": (0.5, {"iron-plate": 5, "pipe": 10}, {"pipe-to-ground": 2}),
    "underground-belt": (1, {"iron-plate": 10, "transport-belt": 5}, {"underground-belt": 2}),
    "small-electric-pole": (0.5, {"wood": 1, "copper-cable": 2}, {"small-electric-pole": 2}),
}

# entity: {field: value} (dump field names; numbers compared to 1e-6 relative)
ENTITIES = {
    "assembling-machine-1": {"crafting_speed": 0.5, "energy_usage_kw": 75, "size": [3, 3]},
    "assembling-machine-2": {"crafting_speed": 0.75, "energy_usage_kw": 150, "drain_kw": 5,
                             "module_slots": 2, "size": [3, 3]},
    "electric-mining-drill": {"mining_speed": 0.5, "mining_area_radius": 2.49,
                              "energy_usage_kw": 90, "size": [3, 3]},
    "burner-mining-drill": {"mining_speed": 0.25, "size": [2, 2]},
    "stone-furnace": {"crafting_speed": 1, "energy_usage_kw": 90, "energy_source": "burner"},
    "steel-furnace": {"crafting_speed": 2, "energy_usage_kw": 90, "energy_source": "burner"},
    "lab": {"researching_speed": 1, "energy_usage_kw": 60, "size": [3, 3]},
    "boiler": {"max_energy_usage_kw": 1800, "size": [3, 2]},
    "steam-engine": {"max_power_output_kw": 900, "fluid_usage_per_s": 30, "size": [3, 5]},
    "offshore-pump": {"pumping_speed_per_s": 1200},
    "burner-inserter": {"rotation_speed": 0.013},
    "inserter": {"rotation_speed": 0.014, "pickup_offset": {"x": 0, "y": -1},
                 "drop_offset": {"x": 0, "y": 1.2}},
    "long-handed-inserter": {"rotation_speed": 0.02, "pickup_offset": {"x": 0, "y": -2},
                             "drop_offset": {"x": 0, "y": 2.2}},
    "fast-inserter": {"rotation_speed": 0.04},
    "transport-belt": {"belt_items_per_s": 15},
    "underground-belt": {"max_underground_distance": 5},
    "pipe-to-ground": {"max_underground_distance": 10},
    "small-electric-pole": {"wire_reach": 7.5, "supply_area_distance": 2.5},
    "medium-electric-pole": {"wire_reach": 9, "supply_area_distance": 3.5},
    "character": {"main_inventory_size": 80, "build_distance": 10, "reach_distance": 10,
                  "running_speed": 0.15},
}

POLLUTION_PER_MIN = {"electric-mining-drill": 10, "burner-mining-drill": 12, "boiler": 30,
                     "stone-furnace": 2, "steel-furnace": 4, "assembling-machine-1": 4,
                     "assembling-machine-2": 3}

STACK_SIZES = {
    100: ["iron-plate", "copper-plate", "iron-gear-wheel", "transport-belt"],
    200: ["electronic-circuit", "copper-cable", "automation-science-pack",
          "logistic-science-pack"],
    50: ["inserter", "electric-mining-drill", "burner-mining-drill", "assembling-machine-1",
         "assembling-machine-2", "stone-furnace", "small-electric-pole", "coal", "iron-ore",
         "copper-ore", "stone"],
    10: ["steam-engine"],
}

# technology: trigger (type, item, count) or unit (count, seconds, packs); and what it unlocks
TRIGGERS = {
    "steam-power": (("craft-item", "iron-plate", 50),
                    ["pipe", "pipe-to-ground", "offshore-pump", "boiler", "steam-engine"]),
    "electronics": (("craft-item", "copper-plate", 10),
                    ["copper-cable", "electronic-circuit", "lab", "inserter",
                     "small-electric-pole"]),
    "automation-science-pack": (("craft-item", "lab", 1), ["automation-science-pack"]),
}
RED = {"automation-science-pack": 1}
RED_GREEN = {"automation-science-pack": 1, "logistic-science-pack": 1}
UNITS = {
    "automation": (10, 10, RED, ["assembling-machine-1", "long-handed-inserter"]),
    "electric-mining-drill": (25, 10, RED, ["electric-mining-drill"]),
    "logistics": (20, 15, RED, ["underground-belt", "splitter"]),
    "steel-processing": (50, 5, RED, None),
    "logistic-science-pack": (75, 5, RED, ["logistic-science-pack"]),
    "fast-inserter": (30, 15, RED, ["fast-inserter"]),
    "automation-2": (40, 15, RED_GREEN, ["assembling-machine-2"]),
    "advanced-material-processing": (75, 30, RED_GREEN, ["steel-furnace"]),
    "logistics-2": (200, 30, RED_GREEN, None),
}


def _close(a, b):
    if isinstance(b, (int, float)) and isinstance(a, (int, float)):
        return abs(a - b) <= 1e-6 * max(1, abs(b))
    if isinstance(b, dict) and isinstance(a, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k]) for k in b)
    return a == b


def _amounts(lst):
    return {i["name"]: i["amount"] for i in lst or []}


def measured_mismatches(d: dict) -> list[str]:
    """Every Measured number that the dump `d` ({recipes, items, entities, technologies}, each
    {name: record}) does not hold, as one line each."""
    out = []
    for name, (secs, ings, prods) in RECIPES.items():
        r = d["recipes"].get(name)
        if r is None:
            out.append(f"recipe {name} missing")
            continue
        got = (r["seconds"], _amounts(r["ingredients"]), _amounts(r["products"]))
        if not (_close(got[0], secs) and got[1] == ings and got[2] == prods):
            out.append(f"recipe {name}: {got} != {(secs, ings, prods)}")
    for name, want in ENTITIES.items():
        e = d["entities"].get(name)
        if e is None:
            out.append(f"entity {name} missing")
            continue
        for k, v in want.items():
            if not _close(e.get(k), v):
                out.append(f"entity {name}.{k}: {e.get(k)} != {v}")
    for name, v in POLLUTION_PER_MIN.items():
        got = (d["entities"].get(name) or {}).get("emissions_per_minute", {}).get("pollution")
        if got is None or not _close(round(got, 6), v):
            out.append(f"entity {name} pollution/min: {got} != {v}")
    for size, names in STACK_SIZES.items():
        for name in names:
            got = (d["items"].get(name) or {}).get("stack_size")
            if got != size:
                out.append(f"item {name} stack size: {got} != {size}")
    for name, ((kind, item, count), unlocks) in TRIGGERS.items():
        t = d["technologies"].get(name) or {}
        tr = t.get("trigger") or {}
        if (tr.get("type"), tr.get("item"), tr.get("count")) != (kind, item, count):
            out.append(f"technology {name} trigger: {tr} != {(kind, item, count)}")
        if t.get("unlocks") != unlocks:
            out.append(f"technology {name} unlocks: {t.get('unlocks')} != {unlocks}")
    for name, (count, secs, packs, unlocks) in UNITS.items():
        t = d["technologies"].get(name) or {}
        u = t.get("unit") or {}
        if (u.get("count"), u.get("seconds"), u.get("packs")) != (count, secs, packs):
            out.append(f"technology {name} unit: {u} != {(count, secs, packs)}")
        if unlocks is not None and t.get("unlocks") != unlocks:
            out.append(f"technology {name} unlocks: {t.get('unlocks')} != {unlocks}")
    return out


@pytest.fixture(scope="module")
def snap():
    return json.loads(SNAPSHOT.read_text())


def test_snapshot_is_2_1_25_and_complete(snap):
    assert snap["game_version"] == "2.1.25"
    for s in ("recipes", "items", "entities", "technologies"):
        assert len(snap[s]) == snap["counts"][s] > 0, s
        assert all(name == rec["name"] for name, rec in snap[s].items())


def test_snapshot_holds_the_measured_numbers(snap):
    assert measured_mismatches(snap) == []


def test_mismatches_are_reported(snap):
    bad = json.loads(json.dumps(snap))
    bad["recipes"]["iron-gear-wheel"]["seconds"] = 1
    bad["entities"]["fast-inserter"]["rotation_speed"] = 0.05
    del bad["items"]["coal"]
    found = measured_mismatches(bad)
    assert len(found) == 3, found
    assert any("iron-gear-wheel" in f for f in found)
    assert any("fast-inserter.rotation_speed" in f for f in found)
    assert any("coal" in f for f in found)


def _research(snap, names):
    packs, lab_s = {}, 0
    for n in names:
        u = snap["technologies"][n]["unit"]
        for p, a in u["packs"].items():
            packs[p] = packs.get(p, 0) + a * u["count"]
        lab_s += u["count"] * u["seconds"]
    return packs, lab_s


def _prerequisites(snap, name, seen=None):
    seen = set() if seen is None else seen
    for p in snap["technologies"][name]["prerequisites"]:
        if p not in seen:
            seen.add(p)
            _prerequisites(snap, p, seen)
    return seen


def test_research_through_automation_2(snap):
    # The plan's "through automation-2: 250 red + 40 green, ~2300 lab-seconds" is the path with
    # electric mining drills, logistics and fast inserters on it ...
    path = ["automation", "electric-mining-drill", "logistics", "steel-processing",
            "logistic-science-pack", "fast-inserter", "automation-2"]
    packs, lab_s = _research(snap, path)
    assert packs == {"automation-science-pack": 250, "logistic-science-pack": 40}
    assert lab_s == 2325
    # ... automation-2's own prerequisites alone are 175 red + 40 green, 1325 lab-seconds.
    pre = _prerequisites(snap, "automation-2") | {"automation-2"}
    with_unit = sorted(n for n in pre if "unit" in snap["technologies"][n])
    assert with_unit == ["automation", "automation-2", "logistic-science-pack",
                         "steel-processing"]
    assert sorted(pre - set(with_unit)) == ["automation-science-pack", "electronics",
                                            "steam-power"]
    packs, lab_s = _research(snap, with_unit)
    assert packs == {"automation-science-pack": 175, "logistic-science-pack": 40}
    assert lab_s == 1325


def test_fluid_connections_are_given_per_direction(snap):
    engine = snap["entities"]["steam-engine"]["fluid_boxes"][0]
    assert engine["filter"] == "steam"
    ends = sorted(c["positions"]["north"]["y"] for c in engine["connections"])
    assert ends == [-2, 2]  # the 3x5 engine's two ends, facing north
    for c in engine["connections"]:
        assert set(c["positions"]) == {"north", "east", "south", "west"}
    ptg = snap["entities"]["pipe-to-ground"]["fluid_boxes"][0]["connections"]
    assert [c.get("max_underground_distance") for c in ptg if c["type"] == "underground"] == [10]
