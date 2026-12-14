"""ap_overview against the real game (2.1.25), server-only: two rows of gear assemblers on one
powered spot (starved, and full with no taker) are one module once the sweep has sampled them."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_machines import clear_spot, put
from test_ingame_observe_scale import take_events
from test_ingame_space import lua, run_ticks
from test_ingame_underused import by_unit


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def test_overview_groups_the_sweep_state_into_a_module(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h, 18, 8)
    units = []
    for r, name in enumerate(["assembling-machine-1", "assembling-machine-2"]):
        y = y0 + 1 + 4 * r
        units += [put(h, name, x0 + 1 + 4 * i, y) for i in range(3)]
        put(h, "small-electric-pole", x0 + 3, y)
        put(h, "small-electric-pole", x0 + 7, y)
    put(h, "small-electric-pole", x0 + 11, y0 + 3)
    lua(h, "local s=game.surfaces.nauvis local f=game.forces.player "
           f"local e=s.create_entity{{name='electric-energy-interface',position={{{x0 + 13},{y0 + 3}}},force=f}} "
           "e.power_production=1e9/60 e.power_usage=0 e.electric_buffer_size=1e10 e.energy=1e10")
    for n in units:
        lua(h, by_unit(n, "e.set_recipe('iron-gear-wheel')"))
    for n in units[3:]:   # a full output, nothing takes it
        lua(h, by_unit(n, "e.get_inventory(defines.inventory.crafter_input).insert{name='iron-plate',"
                          "count=100} e.get_inventory(defines.inventory.crafter_output).insert{"
                          "name='iron-gear-wheel',count=100}"))
    start_run(h)
    take_events(h)
    run_ticks(h, 3000)
    r = h.rcon("ap_overview", {})
    print("ap_overview:", r)
    assert r["ok"] and r["swept"] is True
    gears = [g for g in r["groups"] if g["label"] == "iron-gear-wheel"
             and x0 <= g["x1"] and g["x2"] <= x0 + 14]
    assert len(gears) == 1
    g = gears[0]
    assert g["count"] == 6 and g["machines"] == {"assembling-machine-1": 3,
                                                 "assembling-machine-2": 3}
    assert g["working_pct"] <= 10
    assert set(g["idle"]) >= {"no_ingredients", "output_full"}
    assert g["missing"] == {"iron-plate": g["missing"]["iron-plate"]}
