"""resources_low against the real game (2.1.25), server-only.

A powered electric mining drill on a small stone patch planted for the test (25 tiles x 30 ore:
~25 game minutes at 30 ore a minute) and a second, untouched stone patch three chunks east, both
in charted land: the mod measures the ore under the drill twice (two game minutes apart), raises
resources_low under 30 minutes with the untouched patch listed, and again under 10 minutes."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_machines import clear_spot, put
from test_ingame_observe_scale import take_events
from test_ingame_space import lua, run_ticks

SLICE = 3600


def plant(h, x1, y1, w, hh, amount):
    lua(h, f"local s=game.surfaces.nauvis for x={x1},{x1 + w - 1} do for y={y1},{y1 + hh - 1} do "
           f"s.create_entity{{name='stone',amount={amount},position={{x+0.5,y+0.5}}}} end end")


def unplant(h, x1, y1, x2, y2):
    lua(h, f"for _,e in pairs(game.surfaces.nauvis.find_entities_filtered{{type='resource',"
           f"area={{{{{x1},{y1}}},{{{x2},{y2}}}}}}}) do e.destroy() end")


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    harness.planted = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})
    for box in harness.planted:
        unplant(harness, *box)


def test_a_small_patch_running_out_raises_resources_low_with_an_untouched_patch(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h, 20, 12)
    plant(h, x0 + 1, y0 + 1, 5, 5, 30)                       # the patch the drill works
    h.planted.append((x0, y0, x0 + 7, y0 + 7))
    fx, fy = x0 + 96, y0 + 1                                 # three chunks east: its own patch
    unplant(h, fx - 1, fy - 1, fx + 4, fy + 4)
    plant(h, fx, fy, 3, 3, 2000)
    h.planted.append((fx - 1, fy - 1, fx + 4, fy + 4))
    put(h, "electric-mining-drill", x0 + 3.5, y0 + 3.5)      # mining area: the 5 x 5 tiles
    put(h, "iron-chest", x0 + 3.5, y0 + 1.5)                 # its drop position (facing north)
    put(h, "small-electric-pole", x0 + 6.5, y0 + 3.5)
    eei = put(h, "electric-energy-interface", x0 + 9, y0 + 4)
    lua(h, "for _,e in pairs(game.surfaces.nauvis.find_entities_filtered{name="
           "'electric-energy-interface',force='player'}) do if e.unit_number==" + str(eei) +
           " then e.power_production=1e9/60 e.power_usage=0 e.electric_buffer_size=1e10 "
           "e.energy=1e10 end end")
    start_run(h)
    take_events(h)
    got = []
    for _ in range(7):                                       # 7 game minutes
        run_ticks(h, SLICE)
        got += [e for e in take_events(h) if e["event"] == "resources_low"]
    print("resources_low:", got)
    stone = [g for g in h.rcon("ap_overview", {})["groups"] if g["label"] == "stone"]
    assert len(got) == 1, (got, stone)
    e = got[0]
    assert e["resource"] == "stone" and e["drills"] == 1 and e["surface"] == "nauvis"
    assert 10 <= e["minutes_left"] < 30 and 20 <= e["per_min"] <= 40, e
    assert 300 <= e["ore_left"] <= 750
    near = [p for p in e.get("patches", []) if abs(p["position"]["x"] - (fx + 1.5)) < 1
            and abs(p["position"]["y"] - (fy + 1.5)) < 1]
    assert near and near[0]["amount"] == 18000 and near[0]["tiles"] == 9, e
    assert all(p["distance"] > 10 for p in e["patches"])     # never the patch being mined
    # the patch nearly gone (a cut of every tile): the 10-minute stage comes once
    lua(h, f"for _,r in pairs(game.surfaces.nauvis.find_entities_filtered{{type='resource',"
           f"area={{{{{x0},{y0}}},{{{x0 + 7},{y0 + 7}}}}}}}) do r.amount=math.min(r.amount,6) end")
    more = []
    for _ in range(4):
        run_ticks(h, SLICE)
        more += [e for e in take_events(h) if e["event"] == "resources_low"]
    print("resources_low again:", more)
    assert len(more) == 1 and more[0]["minutes_left"] < 10, more
    ov = h.rcon("ap_overview", {})
    print("overview:", [g for g in ov["groups"] if g["label"] == "stone"])
