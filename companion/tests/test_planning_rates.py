"""The ratio calculator (planning/rates.py) on the 2.1.25 snapshot, against the green-science
plan's Measured numbers (docs/archive/superpowers/plans/2026-12-08-green-science.md), and the MCP tools
calc_rates / calc_research over FakeGame."""
import json
from pathlib import Path

import pytest

from autopilot.planning import rates
from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"
AM2 = {"crafting": "assembling-machine-2"}
# Task 1, in the world: 10 AM2 working drew 1.55 MW; the boiler burnt 0.389 coal/s for it
MEASURED_AM2_W = 1.55e6 / 10
MEASURED_COAL_PER_W = 0.389 / 1.55e6
DRILL_W = 90e3  # electric mining drill, prototype (no drain)


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def _size(r) -> int:
    return len(json.dumps(r, separators=(",", ":")))


def _machines(r) -> dict[str, int]:
    return {g["recipe"]: g["machines_ceil"] for g in r["recipes"]}


@pytest.fixture(scope="module")
def green10(gd):
    return rates.calculate(gd, {"logistic-science-pack": 10}, AM2)


# ------------------------------------------------------------------ the plan's cases

def test_green_10_per_s_with_am2(green10):
    m = _machines(green10)
    assert {k: m[k] for k in ("logistic-science-pack", "inserter", "transport-belt",
                              "iron-gear-wheel", "electronic-circuit", "copper-cable")} == {
        "logistic-science-pack": 80, "inserter": 7, "transport-belt": 4,
        "iron-gear-wheel": 10, "electronic-circuit": 7, "copper-cable": 10}
    assert green10["smelted_per_s"] == {"iron-plate": 55, "copper-plate": 15}
    assert m["iron-plate"] == 176 and m["copper-plate"] == 48  # stone furnaces
    d = green10["drills"]["by_ore"]
    assert d["iron-ore"]["ceil"] == 110 and d["copper-ore"]["ceil"] == 30
    assert d["coal"]["ceil"] == 27  # furnaces' and boilers' coal, the coal drills' power included
    assert green10["drills"]["total"] == 167
    assert green10["locked"] == ["copper-cable", "electronic-circuit", "inserter",
                                 "logistic-science-pack"]


def test_green_power_fuel_pollution_against_the_measured_numbers(green10):
    p = green10["power"]
    measured = 118 * MEASURED_AM2_W + 167 * DRILL_W
    assert p["total_w"] == pytest.approx(measured, rel=0.05)
    assert p["consumers_w"]["assembling-machine-2"] == pytest.approx(118 * MEASURED_AM2_W,
                                                                    rel=0.05)
    assert p["steam"] == {"steam_engines": 38, "boilers": 19, "offshore_pumps": 1,
                          "water_per_s": pytest.approx(1110.667, abs=0.01)}
    f = green10["fuel_per_s"]
    assert f["boiler"] == pytest.approx(p["total_w"] * MEASURED_COAL_PER_W, rel=0.05)
    assert f["stone-furnace"] == pytest.approx(224 * 90e3 / 4e6, abs=0.01)
    assert f["total_per_s"] == pytest.approx(13.37, abs=0.01)
    pol = green10["pollution_per_min"]
    assert pol["assembling-machine-2"] == 118 * 3 and pol["stone-furnace"] == 224 * 2
    assert pol["electric-mining-drill"] == 167 * 10
    assert 2900 < pol["total"] < 3100  # the plan: ~3000 pollution/min


def test_green_belts_and_inserters(green10):
    items = green10["items"]
    assert items["iron-plate"]["belts"] == pytest.approx(55 / 15, abs=0.001)
    assert items["iron-plate"]["lanes"] == "needs 4 belts"
    assert items["copper-plate"]["lanes"] == "needs both lanes"
    assert items["logistic-science-pack"]["lanes"] == "needs both lanes"
    gear = next(g for g in green10["recipes"] if g["recipe"] == "iron-gear-wheel")
    # 1.5 crafts/s each: 3 plates/s in over the measured 0.86 items/s of an inserter
    assert gear["inserters"] == {"in": 4, "out": 2, "in_per_s": 3.0, "out_per_s": 1.5}
    furnace = next(g for g in green10["recipes"] if g["recipe"] == "iron-plate")
    # ore 1/3.2 s plus its coal
    assert furnace["inserters"]["in_per_s"] == pytest.approx(0.3125 + 0.0225, abs=0.001)
    assert green10["inserter"] == {"name": "inserter", "in_items_per_s": 0.86,
                                   "out_items_per_s": 0.86}


def test_red_1_per_s_with_am1(gd):
    r = rates.calculate(gd, {"automation-science-pack": 1}, {"crafting": "assembling-machine-1"})
    m = _machines(r)
    assert m["automation-science-pack"] == 10 and m["iron-gear-wheel"] == 1
    assert r["smelted_per_s"] == {"iron-plate": 2, "copper-plate": 1}
    assert m["iron-plate"] == 7 and m["copper-plate"] == 4  # 6.4 and 3.2 stone furnaces
    assert r["drills"]["by_ore"]["iron-ore"]["ceil"] == 4
    assert r["power"]["consumers_w"]["assembling-machine-1"] == 11 * (75e3 + 2.5e3)
    assert r["power"]["steam"]["boilers"] == 1 and r["power"]["steam"]["steam_engines"] == 2


def test_research_to_automation_2(gd):
    r = rates.research(gd, [], ["electric-mining-drill", "logistics", "fast-inserter",
                                "automation-2"])
    assert r["packs"] == {"automation-science-pack": 250, "logistic-science-pack": 40}
    assert r["lab_seconds"] == 2325
    alone = rates.research(gd, [], ["automation-2"], labs=10)
    assert alone["packs"] == {"automation-science-pack": 175, "logistic-science-pack": 40}
    assert alone["lab_seconds"] == 1325 and alone["labs"]["game_seconds"] == 132.5
    assert [t["technology"] for t in alone["triggers"]] == [
        "electronics", "steam-power", "automation-science-pack"]
    order = alone["order"]
    for name in order:  # each after its prerequisites
        for p in gd.technologies[name].prerequisites:
            assert order.index(p) < order.index(name)
    assert order[-1] == "automation-2"


def test_research_from_what_is_done(gd):
    done = ["electronics", "steam-power", "automation-science-pack", "automation"]
    r = rates.research(gd, done, ["automation-2", "automation"])
    # logistic-science-pack 75, steel-processing 50, automation-2 40 red
    assert r["packs"] == {"automation-science-pack": 165, "logistic-science-pack": 40}
    assert "automation" not in r["order"] and r["already_researched"] == ["automation"]
    assert r["triggers"] == []


def test_every_recipe_in_the_snapshot_terminates_small_and_loops_only_on_catalysts(gd):
    for name, recipe in sorted(gd.recipes.items()):
        for p in recipe.products:
            r = rates.calculate(gd, {p.name: 1}, recipes={p.name: name})
            assert _size(r) < 8000, (name, p.name)
    # with the usual recipes no item's chain is a loop, but the egg that hatches eggs
    looped = {}
    for item in sorted({p.name for rr in gd.recipes.values() for p in rr.products}):
        r = rates.calculate(gd, {item: 1})
        if "loop_inputs_per_s" in r:
            looped[item] = set(r["loop_inputs_per_s"])
    assert set(looped) == {"pentapod-egg", "biochamber", "agricultural-science-pack"}
    assert all(v == {"pentapod-egg"} for v in looped.values())
    egg = gd.recipes["pentapod-egg"]
    assert egg.made("pentapod-egg") > 0 and "pentapod-egg" in {i.name for i in egg.ingredients}


# ------------------------------------------------------------------ choices and refusals

def test_items_without_a_named_recipe_are_listed_not_guessed(gd):
    r = rates.calculate(gd, {"plastic-bar": 1}, {"chemistry": "chemical-plant"})
    assert r["items"]["petroleum-gas"]["raw"] == "choose_recipe"
    assert "basic-oil-processing" in r["choose_recipe"]["petroleum-gas"]
    assert "belts" not in r["items"]["petroleum-gas"]  # a fluid
    chosen = rates.calculate(gd, {"plastic-bar": 1}, recipes={
        "petroleum-gas": "basic-oil-processing"})
    assert "petroleum-gas" not in chosen["choose_recipe"]
    assert chosen["items"]["crude-oil"]["raw"] == "choose_recipe"  # barrels only: never guessed
    wood = rates.calculate(gd, {"small-electric-pole": 2})
    assert wood["no_recipe"] == ["wood"]


def test_machine_overrides_by_recipe_and_smelter(gd):
    r = rates.calculate(gd, {"logistic-science-pack": 1},
                        {"crafting": "assembling-machine-1",
                         "logistic-science-pack": "assembling-machine-2"},
                        smelter="steel-furnace", inserter="fast-inserter")
    m = {g["recipe"]: g["machine"] for g in r["recipes"]}
    assert m["logistic-science-pack"] == "assembling-machine-2"
    assert m["inserter"] == "assembling-machine-1" and m["iron-plate"] == "steel-furnace"
    assert _machines(r)["logistic-science-pack"] == 8 and _machines(r)["iron-plate"] == 9
    assert r["inserter"]["in_items_per_s"] == 2.5
    # electromagnetics or crafting: the given crafting machine, not the electromagnetic plant
    assert m["electronic-circuit"] == "assembling-machine-1"


def test_default_machine_is_the_slowest(gd):
    r = rates.calculate(gd, {"iron-gear-wheel": 1})
    assert {g["recipe"]: g["machine"] for g in r["recipes"]} == {
        "iron-gear-wheel": "assembling-machine-1", "iron-plate": "stone-furnace"}


def test_burner_drill_and_wood_fuel(gd):
    r = rates.calculate(gd, {"iron-plate": 1}, drill="burner-mining-drill", fuel="wood")
    assert r["drills"]["by_ore"]["iron-ore"]["ceil"] == 4  # 0.25 ore/s each
    assert "electric-mining-drill" not in r["power"]["consumers_w"]
    assert r["fuel_per_s"]["burner-mining-drill"] == pytest.approx(4 * 150e3 / 2e6, abs=1e-3)
    assert r["fuel_per_s"]["fuel"] == "wood" and r["no_recipe"] == ["wood"]
    assert "coal" not in r["raw_per_s"]


@pytest.mark.parametrize("kwargs,match", [
    ({"targets": {}}, "targets"),
    ({"targets": {"no-such-item": 1}}, "no item"),
    ({"targets": {"iron-plate": 0}}, "positive"),
    ({"targets": {"iron-plate": 1}, "machines": {"crafting": "stone-furnace"}}, "can't craft"),
    ({"targets": {"iron-plate": 1}, "machines": {"nonsense": "assembling-machine-1"}},
     "neither"),
    ({"targets": {"iron-plate": 1}, "machines": {"crafting": "nothing"}}, "no entity"),
    ({"targets": {"iron-plate": 1}, "smelter": "assembling-machine-2"}, "can't craft"),
    ({"targets": {"iron-plate": 1}, "drill": "stone-furnace"}, "not a mining drill"),
    ({"targets": {"iron-plate": 1}, "belt": "inserter"}, "not a belt"),
    ({"targets": {"iron-plate": 1}, "inserter": "bulk-inserter"}, "measured only"),
    ({"targets": {"iron-plate": 1}, "fuel": "iron-ore"}, "not a fuel"),
    ({"targets": {"iron-plate": 1}, "recipes": {"iron-plate": "iron-gear-wheel"}},
     "does not make"),
])
def test_bad_input_raises(gd, kwargs, match):
    with pytest.raises(ValueError, match=match):
        rates.calculate(gd, **kwargs)


def test_research_bad_input(gd):
    with pytest.raises(ValueError, match="no technology"):
        rates.research(gd, [], ["no-such-tech"])
    with pytest.raises(ValueError, match="at least one"):
        rates.research(gd, [], [])


def test_deterministic(gd):
    a = rates.calculate(gd, {"logistic-science-pack": 10, "automation-science-pack": 10}, AM2)
    b = rates.calculate(gd, {"automation-science-pack": 10, "logistic-science-pack": 10}, AM2)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert _size(a) < 8000
    # red and green together: the shared gears and plates add up
    assert a["smelted_per_s"]["iron-plate"] == 55 + 20
    assert a["smelted_per_s"]["copper-plate"] == 15 + 10


# ------------------------------------------------------------------ the MCP tools

async def test_calc_rates_tool_fetches_the_dump_once_and_logs(tools, fake_game, run):
    r = await tools.call("calc_rates", {"targets": {"logistic-science-pack": 10},
                                        "machines": AM2})
    assert r["status"] == "ok" and _machines(r)["logistic-science-pack"] == 80
    assert fake_game.dump_calls == 3  # the three parts
    assert (run.dir / "gamedata.json").exists()
    r2 = await tools.call("calc_rates", {"targets": {"automation-science-pack": 1}})
    assert r2["status"] == "ok" and fake_game.dump_calls == 3  # cached
    calls = [e for e in run.timeline_entries() if e["kind"] == "tool_call"]
    assert [c["tool"] for c in calls[-2:]] == ["calc_rates", "calc_rates"]
    assert calls[-2]["result"]["drills"]["total"] == 167


async def test_gamedata_fetched_again_after_research(tools, fake_game):
    r = await tools.call("calc_research", {"technologies": ["automation-2"]})
    assert r["packs"] == {"automation-science-pack": 175, "logistic-science-pack": 40}
    assert fake_game.dump_calls == 3
    fake_game.researched |= {"electronics", "steam-power", "automation-science-pack",
                             "automation"}
    r = await tools.call("calc_research", {"technologies": ["automation-2"], "labs": 5})
    assert fake_game.dump_calls == 6
    assert r["packs"] == {"automation-science-pack": 165, "logistic-science-pack": 40}
    assert r["labs"]["game_seconds"] == (50 * 5 + 75 * 5 + 40 * 15) / 5
    r = await tools.call("calc_rates", {"targets": {"automation-science-pack": 1}})
    assert "automation-science-pack" not in r.get("locked", [])  # unlocked by its trigger
    assert fake_game.dump_calls == 6
    r = await tools.call("calc_research", {"technologies": ["automation-2"],
                                           "assume_researched": ["steel-processing"]})
    assert r["packs"] == {"automation-science-pack": 115, "logistic-science-pack": 40}


async def test_gamedata_kept_in_the_run_dir_is_reused(game, run, settings, live_run, fake_game):
    from autopilot.tools import build_server
    first = build_server(game, run, settings)
    await first.dispatch("calc_rates", {"targets": {"iron-plate": 1}})
    assert fake_game.dump_calls == 3
    second = build_server(game, run, settings)  # e.g. after a resume
    r = await second.dispatch("calc_rates", {"targets": {"iron-plate": 1}})
    assert r["status"] == "ok" and fake_game.dump_calls == 3


@pytest.mark.parametrize("args,reason", [
    ({}, "targets"),
    ({"targets": {"iron-plate": "5"}}, "number"),
    ({"targets": {"iron-plate": -1}}, "above 0"),
    ({"targets": {"Iron Plate": 1}}, "item names"),
    ({"targets": {"iron-plate": 1}, "machines": {"crafting": 5}}, "names like"),
    ({"targets": {"iron-plate": 1}, "smelter": 3}, "smelter"),
    ({"targets": {"iron-plate": 1}, "machines": {"crafting": "stone-furnace"}}, "can't craft"),
    ({"targets": {"no-such": 1}}, "no item"),
])
async def test_calc_rates_bad_args(tools, args, reason):
    r = await tools.call("calc_rates", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and reason in r["detail"], r


@pytest.mark.parametrize("args,reason", [
    ({}, "technologies"),
    ({"technologies": []}, "technologies"),
    ({"technologies": ["no-such-tech"]}, "no technology"),
    ({"technologies": ["automation"], "labs": 0}, "labs"),
    ({"technologies": ["automation"], "assume_researched": "automation"}, "assume"),
])
async def test_calc_research_bad_args(tools, args, reason):
    r = await tools.call("calc_research", args)
    assert r["status"] == "error" and r["reason"] == "bad_args" and reason in r["detail"], r
