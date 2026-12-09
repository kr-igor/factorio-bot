"""GameData from the committed prototype snapshot (tests/data/game-2.1.25.json) and from
hand-written dumps (the mod's quirks: empty lists as {}, sections as lists)."""
import dataclasses
import json
from pathlib import Path

import pytest

from autopilot.planning.gamedata import GameData

SNAPSHOT = Path(__file__).parent / "data" / "game-2.1.25.json"


@pytest.fixture(scope="module")
def gd():
    return GameData.load(SNAPSHOT)


def test_snapshot_loads_every_section(gd):
    snap = json.loads(SNAPSHOT.read_text())
    assert gd.game_version == "2.1.25"
    for section in ("recipes", "items", "entities", "technologies"):
        assert len(getattr(gd, section)) == snap["counts"][section]


def test_records_are_frozen(gd):
    with pytest.raises(dataclasses.FrozenInstanceError):
        gd.recipes["iron-plate"].seconds = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        gd.entities["inserter"].rotation_speed = 1


def test_recipe_facts(gd):
    r = gd.recipes["transport-belt"]
    assert r.seconds == 0.5 and r.made("transport-belt") == 2 and r.made("iron-plate") == 0
    assert {(i.name, i.amount) for i in r.ingredients} == {("iron-plate", 1),
                                                         ("iron-gear-wheel", 1)}
    assert gd.recipes["iron-plate"].enabled and not gd.recipes["inserter"].enabled
    assert gd.recipes["basic-oil-processing"].ingredients[0].type == "fluid"


def test_recipe_for_is_the_recipe_named_after_the_item(gd):
    assert gd.recipe_for("iron-plate").name == "iron-plate"  # not casting-iron (Space Age)
    assert set(gd.recipes_for("iron-plate")) == {"iron-plate", "casting-iron"}
    assert gd.recipe_for("iron-gear-wheel").name == "iron-gear-wheel"
    # made only by recipes named otherwise: the caller chooses
    assert gd.recipe_for("petroleum-gas") is None
    assert "basic-oil-processing" in gd.recipes_for("petroleum-gas")
    # made by nothing
    assert gd.recipe_for("wood") is None and gd.recipes_for("wood") == ()


def test_crafting_machines_slowest_first_without_the_character(gd):
    assert [e.name for e in gd.crafting_machines("crafting")] == [
        "assembling-machine-1", "assembling-machine-2", "assembling-machine-3"]
    assert [e.name for e in gd.crafting_machines("smelting")] == [
        "stone-furnace", "electric-furnace", "steel-furnace"]
    assert gd.crafting_machines("hand-crafting") == []


def test_entity_energy_as_measured(gd):
    am2 = gd.entities["assembling-machine-2"]
    # measured: 10 working AM2 drew 1.55 MW, the 5 kW drain on top of 150 kW
    assert am2.is_electric and am2.working_kw == pytest.approx(155)
    assert am2.pollution_per_min == 3 and am2.crafting_speed == 0.75
    furnace = gd.entities["stone-furnace"]
    assert furnace.is_burner and furnace.working_kw == 90 and furnace.burner_effectivity == 1
    assert gd.entities["electric-mining-drill"].working_kw == 90
    assert gd.entities["boiler"].pollution_per_min == pytest.approx(30)
    assert gd.entities["transport-belt"].belt_items_per_s == 15
    assert gd.entities["inserter"].raw["pickup_offset"] == {"x": 0, "y": -1}
    assert gd.items["coal"].fuel_value_mj == 4


def test_technologies(gd):
    t = gd.technologies["automation-2"]
    assert t.prerequisites == ("automation", "logistic-science-pack", "steel-processing")
    assert t.unit_count == 40 and t.unit_seconds == 15
    assert t.packs == {"automation-science-pack": 1, "logistic-science-pack": 1}
    assert gd.technologies["electronics"].trigger["item"] == "copper-plate"
    assert gd.researched() == set()  # the snapshot is a fresh map


def test_hand_written_dump_with_the_mods_empty_tables():
    d = {"game_version": "2.1.25",
         "recipes": [{"name": "r", "seconds": 1, "categories": {}, "ingredients": {},
                      "products": [{"name": "x", "amount": 1, "type": "item"}],
                      "enabled": True}],
         "items": {"x": {"name": "x", "stack_size": 50}},
         "entities": [{"name": "e", "type": "container", "placed_by": {}}],
         "technologies": [{"name": "t", "prerequisites": {}, "unlocks": {}, "researched": True,
                           "unit": {"count": 1, "seconds": 5, "packs": []}}]}
    gd = GameData.from_dump(d)
    assert gd.recipes["r"].categories == () and gd.recipes["r"].ingredients == ()
    assert gd.recipe_for("x") is None and gd.recipes_for("x") == ("r",)
    assert gd.entities["e"].size == (1, 1) and gd.entities["e"].placed_by == ()
    assert gd.technologies["t"].packs == {} and gd.researched() == {"t"}


def test_same_dump_same_gamedata():
    a, b = GameData.load(SNAPSHOT), GameData.load(SNAPSHOT)
    assert a.recipes == b.recipes and a.technologies == b.technologies
    assert [e.name for e in a.crafting_machines("crafting")] == \
        [e.name for e in b.crafting_machines("crafting")]
