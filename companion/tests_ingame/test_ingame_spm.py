"""ap_spm against the real game (2.1.25), server-only: labs consuming red packs give a full-set SPM
above 0 and name the limiting pack; no research gives 0 with a reason."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_configure_research import dev_research
from test_ingame_machines import clear_spot, ok, put
from test_ingame_space import lua, run_ticks

RED = "automation-science-pack"


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    for t in ("electronics", "steam-power", RED):
        dev_research(harness, t)
    yield harness
    lua(harness, "game.forces.player.research_queue = {}")
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})
    dev_research(harness, "logistics", False)


def test_labs_consuming_red_packs_give_spm_and_the_limiting_pack(h):
    teleport(h, 0, 0)
    lua(h, "game.forces.player.research_queue = {}")
    dev_research(h, "logistics", False)
    start_run(h)
    r = h.rcon("ap_spm", {"seconds": 60})
    print("no research:", r)
    assert r["ok"] is True and r["full_set"] == 0 and "no research" in r["reason"]

    x0, y0 = clear_spot(h, 14, 6)
    labs = [put(h, "lab", x0 + 2 + 4 * i, y0 + 2) for i in range(2)]
    put(h, "small-electric-pole", x0 + 4, y0 + 2)
    put(h, "small-electric-pole", x0 + 8, y0 + 2)
    lua(h, "local s=game.surfaces.nauvis local f=game.forces.player "
           f"local e=s.create_entity{{name='electric-energy-interface',position={{{x0 + 10},{y0 + 2}}},force=f}} "
           "e.power_production=1e9/60 e.power_usage=0 e.electric_buffer_size=1e10 e.energy=1e10")
    for n in labs:
        ok(h, "dev_insert", {"unit_number": n, "items": {RED: 50}})
    lua(h, "game.forces.player.add_research('logistics')")
    run_ticks(h, 3600)
    r = h.rcon("ap_spm", {"seconds": 60})
    print("ap_spm:", r)
    assert r["ok"] is True and r["research"] == "logistics"
    assert r["full_set"] > 0 and r["limited_by"] == RED
    assert r["packs"][RED]["consumed_per_min"] == r["full_set"]
    assert r["labs"]["count"] >= 2
