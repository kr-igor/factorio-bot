"""machines_down and power_short against the real game (2.1.25), server-only.

Buildings are placed with dev_place (force player; test set-up); the alerts are read from
ap_poll's game_events."""
import pytest

from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import ok, take_events, wait_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.placed = []
    yield harness
    end_any_run(harness)
    if harness.placed:
        harness.rcon("dev_remove", {"unit_numbers": harness.placed})


def put(h, name, x, y):
    r = ok(h, "dev_place", {"name": name, "positions": [{"x": x, "y": y}]})
    assert len(r["unit_numbers"]) == 1, (name, r)
    h.placed.extend(r["unit_numbers"])
    return r["unit_numbers"][0]


def clear_spot(h, w=14, h_=6):
    r = h.rcon("dev_find", {"what": "clear_area", "w": w, "h": h_})
    assert r.get("left_top"), r
    return r["left_top"]["x"] + 1, r["left_top"]["y"] + 1


def named(h, kind):
    return [e for e in take_events(h) if e["event"] == kind]


def test_furnaces_without_fuel_raise_machines_down_and_refuelling_clears_it(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    furnaces = [put(h, "stone-furnace", x0 + 2 * i, y0 + 1) for i in range(3)]
    ok(h, "dev_insert", {"unit_number": furnaces[0], "items": {"coal": 20}})  # one is fuelled
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 3000)                        # under two minutes: not yet
    assert named(h, "machines_down") == []
    wait_ticks(h, "w2", 5500)
    ev = named(h, "machines_down")
    print("machines_down:", ev)
    assert len(ev) == 1
    g = [g for g in ev[0]["groups"] if g["name"] == "stone-furnace"][0]
    assert g["reason"] == "no_fuel" and g["count"] >= 2 and g["oldest_minutes"] >= 2
    # refuel the lot: the state clears, no reminder follows
    for f in furnaces[1:]:
        ok(h, "dev_insert", {"unit_number": f, "items": {"coal": 50}})
    wait_ticks(h, "w3", 21000)                       # past the five-minute reminder
    assert [e for e in named(h, "machines_down")
            if any(g["name"] == "stone-furnace" for g in e["groups"])] == []


def test_assemblers_on_a_network_without_power_raise_power_short(h):
    teleport(h, 0, 0)
    x0, y0 = clear_spot(h)
    put(h, "small-electric-pole", x0 + 3, y0 + 1)
    for i in range(2):
        put(h, "assembling-machine-1", x0 + 1 + 4 * i, y0 + 3)
    start_run(h)
    take_events(h)
    wait_ticks(h, "w1", 6500)
    ev = named(h, "power_short")
    print("power_short:", ev)
    assert len(ev) == 1
    assert ev[0]["satisfaction"] < 1 and ev[0]["demand_w"] > 0 and ev[0]["minutes"] >= 1
