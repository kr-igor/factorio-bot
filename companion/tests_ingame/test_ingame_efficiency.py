"""ap_efficiency against the real game (2.1.25), server-only: the starved_line scene (one stone
furnace feeding three gear assemblers, a deliberately wrong ratio) watched for a minute of game
time; the group utilisations, the iron-plate gap and its machine-count fix, and the sampling's
own per-tick cost (ap_perf bucket tick_efficiency)."""
import json

import pytest

from autopilot import perf
from autopilot.planning.efficiency import analyse
from test_ingame_actions import end_any_run, start_run, teleport
from test_ingame_observe_scale import observe, ok, take_events, wait_ticks


@pytest.fixture
def h(harness):
    end_any_run(harness)
    harness.rcon("dev_scene_clear")
    teleport(harness, 0, 0)
    start_run(harness)
    take_events(harness)
    harness.rcon("dev_speed", {"speed": 4})
    yield harness
    harness.rcon("dev_speed", {"speed": 1})
    end_any_run(harness)
    harness.rcon("dev_scene_clear")


def box(sc):
    a = sc["area"]
    return {k: a[k] for k in ("x1", "y1", "x2", "y2")}


def test_a_wrong_ratio_shows_starved_group_and_the_machine_fix(h):
    sc = ok(h, "dev_scene", {"kind": "starved_line"})
    a = box(sc)
    first = observe(h, "ap_efficiency", a)       # starts the watching
    assert first["samples"] >= 1
    h.rcon("ap_perf", {"reset": True})
    wait_ticks(h, "w1", 60 * 60)
    cost = perf.mod_perf(h.rcon("ap_perf", {}))
    print("mod cost per tick (ms):", cost["per_tick_ms"])
    r = observe(h, "ap_efficiency", {**a, "seconds": 60})
    print("raw:", json.dumps(r)[:1500])
    assert 55 <= r["window_s"] <= 62
    by = {x["recipe"]: x for x in r["groups"]}
    gears, plates = by["iron-gear-wheel"], by["iron-plate"]
    assert gears["count"] == 3 and gears["utilisation"] < 0.15
    assert gears["states"]["no_ingredients"] > 0.8
    assert plates["count"] == 1 and plates["utilisation"] > 0.8
    assert gears["full_in"]["iron-plate"] == pytest.approx(6, abs=0.05)
    out = analyse(r)
    print("analysed:", json.dumps(out))
    plate = next(i for i in out["items"] if i["item"] == "iron-plate")
    assert plate["status"] == "short" and plate["demand_s"] == pytest.approx(6, abs=0.05)
    assert plate["supply_s"] == pytest.approx(0.31, abs=0.02)
    add = plate["fix"]["add"]
    assert add["group"] == "stone-furnace:iron-plate" and add["machines"] == 19
    assert out["utilisation"] < 0.5
    assert cost["per_tick_ms"].get("tick_efficiency", 0) < 0.05, cost
