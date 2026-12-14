"""machines_underused against the real game (2.1.25), server-only.

Three rows of gear assemblers on one powered spot, told apart by entity name: assembling-machine-1
with no iron (no_ingredients), assembling-machine-2 with a full output and no taker (output_full),
assembling-machine-3 refilled and emptied every slice (balanced: must not raise)."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_machines import clear_spot, put
from test_ingame_observe_scale import take_events
from test_ingame_space import lua, run_ticks

SLICE = 1500


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def by_unit(n, body):
    return ("for _,e in pairs(game.surfaces.nauvis.find_entities_filtered{type='assembling-machine',"
            f"force='player'}}) do if e.unit_number=={n} then {body} end end")


def test_idle_groups_raise_machines_underused_and_balanced_ones_do_not(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h, 18, 12)
    names = ["assembling-machine-1", "assembling-machine-2", "assembling-machine-3"]
    rows = {}
    for r, name in enumerate(names):
        y = y0 + 1 + 4 * r
        rows[name] = [put(h, name, x0 + 1 + 4 * i, y) for i in range(3)]
        put(h, "small-electric-pole", x0 + 3, y)
        put(h, "small-electric-pole", x0 + 7, y)
    put(h, "small-electric-pole", x0 + 11, y0 + 3)
    # script power (dev_place: the interface is in h.placed, so it is removed afterwards)
    r = h.rcon("dev_place", {"name": "electric-energy-interface", "positions": [{"x": x0 + 13, "y": y0 + 3}],
                             "power_production": 1e9 / 60})
    assert len(r["unit_numbers"]) == 1, r
    h.placed.extend(r["unit_numbers"])
    for units in rows.values():
        for n in units:
            lua(h, by_unit(n, "e.set_recipe('iron-gear-wheel')"))
    full = "assembling-machine-2"
    for n in rows[full]:   # a full output, nothing takes it
        lua(h, by_unit(n, "e.get_inventory(defines.inventory.crafter_input).insert{name='iron-plate',"
                          "count=100} e.get_inventory(defines.inventory.crafter_output).insert{"
                          "name='iron-gear-wheel',count=100}"))
    start_run(h)
    take_events(h)
    got = []
    for i in range(30):    # 12.5 game minutes, the balanced row fed and emptied every slice
        for n in rows["assembling-machine-3"]:
            lua(h, by_unit(n, "e.get_inventory(defines.inventory.crafter_input).insert{name='iron-plate',"
                              "count=100} e.get_inventory(defines.inventory.crafter_output).clear()"))
        run_ticks(h, SLICE)
        got += [e for e in take_events(h) if e["event"] == "machines_underused"]
    print("machines_underused:", got)
    groups = {g["name"]: g for e in got for g in e["groups"]}
    a = groups["assembling-machine-1"]
    assert a["idle_state"] == "no_ingredients" and a["missing_item"] == "iron-plate"
    assert a["count"] == 3 and a["working_pct"] < 60 and a["recipe"] == "iron-gear-wheel"
    b = groups["assembling-machine-2"]
    assert b["idle_state"] == "output_full" and b["product"] == "iron-gear-wheel"
    assert "assembling-machine-3" not in groups
